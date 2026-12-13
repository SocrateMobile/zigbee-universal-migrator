"""Hardware coordinator detection, chip identification, and IEEE compatibility."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from .const import (
    CHIP_DECONZ_CONBEE,
    CHIP_SILABS_EZSP,
    CHIP_TI_ZNP,
    CHIP_UNKNOWN,
    CHIP_ZIGATE,
)
from .models import normalize_ieee

_SOCKET_RE = re.compile(r"^socket://([^:]+):(\d+)$")

_CHIP_SIGNATURES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        CHIP_TI_ZNP,
        (
            "cc2652",
            "cc1352",
            "cc2531",
            "sonoff_zigbee_3.0_usb_dongle_plus",
            "zzh",
            "slaesh",
            "slzb-06",
            "xgg",
            "texas_instruments",
            "znp",
        ),
    ),
    (
        CHIP_SILABS_EZSP,
        (
            "efr32",
            "skyconnect",
            "home_assistant_connect_zbt",
            "sonoff_zigbee_3.0_usb_dongle_plus_v2",
            "ezsp",
            "ember",
            "silabs",
            "cp210",
            "yellow",
            "slzb-06m",
            "slzb-07",
        ),
    ),
    (
        CHIP_DECONZ_CONBEE,
        ("conbee", "raspbee", "dresden_elektronik"),
    ),
    (
        CHIP_ZIGATE,
        ("zigate", "pl2303", "jn5169", "jn5189"),
    ),
)


@dataclass(slots=True)
class CoordinatorDevice:
    """Detected Zigbee coordinator hardware descriptor."""

    path: str
    name: str
    chip_family: str
    is_network: bool = False
    supports_ieee_write: bool = False
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "name": self.name,
            "chip_family": self.chip_family,
            "is_network": self.is_network,
            "supports_ieee_write": self.supports_ieee_write,
            "notes": self.notes,
        }


def identify_chip_family(identifier: str) -> str:
    """Infer coordinator chip family from device path, USB ID, or description."""
    lowered = identifier.lower()
    for family, patterns in _CHIP_SIGNATURES:
        if any(pat in lowered for pat in patterns):
            return family
    return CHIP_UNKNOWN


def _supports_ieee_spoofing(chip_family: str) -> bool:
    """Return True if the chip family supports runtime/NVRAM IEEE address writing."""
    return chip_family in {CHIP_TI_ZNP, CHIP_SILABS_EZSP}


def _scan_serial_ports_sync() -> list[CoordinatorDevice]:
    """Scan `/dev/serial/by-id` and fallback `/dev/ttyUSB*` / `/dev/ttyACM*`."""
    found: list[CoordinatorDevice] = []
    seen_targets: set[str] = set()

    by_id = Path("/dev/serial/by-id")
    if by_id.exists() and by_id.is_dir():
        for entry in sorted(by_id.iterdir()):
            try:
                target = str(entry.resolve())
            except OSError:
                target = str(entry)
            seen_targets.add(target)
            chip = identify_chip_family(entry.name)
            found.append(
                CoordinatorDevice(
                    path=str(entry),
                    name=entry.name.replace("_", " "),
                    chip_family=chip,
                    is_network=False,
                    supports_ieee_write=_supports_ieee_spoofing(chip),
                    notes="Detected via /dev/serial/by-id",
                )
            )

    dev_dir = Path("/dev")
    if dev_dir.exists():
        for pattern in ("ttyUSB*", "ttyACM*", "ttyAMA*", "cu.usb*"):
            for entry in sorted(dev_dir.glob(pattern)):
                if str(entry) in seen_targets:
                    continue
                chip = identify_chip_family(entry.name)
                found.append(
                    CoordinatorDevice(
                        path=str(entry),
                        name=entry.name,
                        chip_family=chip,
                        is_network=False,
                        supports_ieee_write=_supports_ieee_spoofing(chip),
                        notes="Detected serial device",
                    )
                )
    return found


async def async_discover_coordinators(
    hass: Any = None, extra_socket_urls: list[str] | None = None
) -> list[CoordinatorDevice]:
    """Discover local serial and TCP network Zigbee coordinators."""
    if hass is not None:
        devices = await hass.async_add_executor_job(_scan_serial_ports_sync)
    else:
        devices = await asyncio.to_thread(_scan_serial_ports_sync)

    for url in extra_socket_urls or []:
        match = _SOCKET_RE.match(url.strip())
        if not match:
            continue
        host, port = match.groups()
        chip = identify_chip_family(url)
        if chip == CHIP_UNKNOWN:
            chip = CHIP_TI_ZNP  # Most socket:// coordinators (e.g., SLZB-06) default to ZNP/EZSP
        devices.append(
            CoordinatorDevice(
                path=url.strip(),
                name=f"Network Coordinator ({host}:{port})",
                chip_family=chip,
                is_network=True,
                supports_ieee_write=_supports_ieee_spoofing(chip),
                notes="TCP socket coordinator (e.g., SMLIGHT SLZB-06)",
            )
        )
    return devices


def check_ieee_migration_compatibility(
    source_chip: str,
    target_chip: str,
    source_ieee: str,
    target_ieee: str | None = None,
) -> dict[str, Any]:
    """Evaluate IEEE spoofing & NVRAM compatibility when changing coordinator hardware."""
    src_ieee_norm = normalize_ieee(source_ieee)
    tgt_ieee_norm = normalize_ieee(target_ieee) if target_ieee else None

    same_family = source_chip == target_chip and source_chip != CHIP_UNKNOWN
    ieee_matches = tgt_ieee_norm is not None and src_ieee_norm == tgt_ieee_norm

    warnings: list[str] = []
    guidance: list[str] = []

    if not ieee_matches:
        if target_chip == CHIP_TI_ZNP:
            guidance.append(
                f"TI ZNP ({target_chip}) supports automatic IEEE spoofing to {src_ieee_norm} "
                "via zigpy-znp / Open ZigBee Backup restore."
            )
        elif target_chip == CHIP_SILABS_EZSP:
            warnings.append(
                "Silicon Labs EZSP/Ember chips allow writing the IEEE token only once on "
                "blank/unwritten manufacturing tokens or via Universal Silabs Flasher / zigpy-ezsp."
            )
            guidance.append(
                "If IEEE write fails on EZSP, zigpy/Z2M will fall back to the hardware IEEE "
                "and broadcast a coordinator network update; end devices may take a few minutes to rejoin."
            )
        elif target_chip == CHIP_DECONZ_CONBEE:
            warnings.append(
                "ConBee II/III stores its IEEE in factory EEPROM; IEEE spoofing is generally "
                "not supported. Network key, PAN ID, Extended PAN ID and channel will still be restored."
            )
        else:
            warnings.append(
                f"Target chip family ({target_chip}) IEEE write capability is unverified."
            )

    if not same_family:
        warnings.append(
            f"Cross-chip migration detected ({source_chip} -> {target_chip}). "
            "Ensure frame_counter safety margin (+2500) is applied."
        )

    return {
        "compatible": True,
        "same_chip_family": same_family,
        "ieee_matches": ieee_matches,
        "supports_ieee_write": _supports_ieee_spoofing(target_chip),
        "source_ieee": src_ieee_norm,
        "target_ieee": tgt_ieee_norm,
        "warnings": warnings,
        "guidance": guidance,
    }
