"""Hardware coordinator detection, signature catalog, chip identification, and IEEE compatibility."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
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

_SOCKET_RE = re.compile(r"^(?:socket|tcp)://([^:/\s]+):(\d+)$", re.IGNORECASE)
_Z2M_PORT_RE = re.compile(r"^\s*port\s*:\s*['\"]?([^'\"#\n]+)['\"]?", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class CoordinatorSignature:
    """Known Zigbee coordinator hardware signature (USB, GPIO, RJ45 PoE, Wi-Fi)."""

    sig_id: str
    manufacturer: str
    model: str
    chip_family: str
    adapter: str
    transport: str  # "usb", "ethernet_wifi", "usb_ethernet_wifi", "gpio_uart", "wifi"
    default_baudrate: int = 115200
    default_port: int | None = None
    vid_pids: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    notes: str = ""


# Ordered from MOST SPECIFIC to LEAST SPECIFIC so multi-variant models
# (e.g. SLZB-06M vs SLZB-06, ZBDongle-E / Plus V2 vs ZBDongle-P / Plus)
# always match the exact hardware model first.
COORDINATOR_SIGNATURES: tuple[CoordinatorSignature, ...] = (
    # --- dresden elektronik (ConBee / RaspBee) ---
    CoordinatorSignature(
        sig_id="dresden_conbee_iii",
        manufacturer="dresden elektronik",
        model="ConBee III",
        chip_family=CHIP_DECONZ_CONBEE,
        adapter="deconz",
        transport="usb",
        default_baudrate=115200,
        vid_pids=("0403:6015",),
        patterns=("conbee_iii", "conbee iii", "conbee_3", "conbee3"),
        notes="dresden elektronik ConBee III (SiLabs EFR32MG21 + FTDI, firmware deCONZ).",
    ),
    CoordinatorSignature(
        sig_id="dresden_conbee_ii",
        manufacturer="dresden elektronik",
        model="ConBee II",
        chip_family=CHIP_DECONZ_CONBEE,
        adapter="deconz",
        transport="usb",
        default_baudrate=115200,
        vid_pids=("1cf1:0030",),
        patterns=("conbee_ii", "conbee ii", "conbee_2", "conbee2", "1cf1:0030"),
        notes="dresden elektronik ConBee II (ATSAMR21B18, EEPROM IEEE).",
    ),
    CoordinatorSignature(
        sig_id="dresden_conbee_i",
        manufacturer="dresden elektronik",
        model="ConBee",
        chip_family=CHIP_DECONZ_CONBEE,
        adapter="deconz",
        transport="usb",
        default_baudrate=38400,
        patterns=("conbee", "dresden_elektronik"),
        notes="dresden elektronik ConBee (FTDI).",
    ),
    CoordinatorSignature(
        sig_id="dresden_raspbee_ii",
        manufacturer="dresden elektronik",
        model="RaspBee II",
        chip_family=CHIP_DECONZ_CONBEE,
        adapter="deconz",
        transport="gpio_uart",
        default_baudrate=38400,
        patterns=("raspbee_ii", "raspbee ii", "raspbee_2", "raspbee2"),
        notes="dresden elektronik RaspBee II (Raspberry Pi GPIO UART).",
    ),
    CoordinatorSignature(
        sig_id="dresden_raspbee",
        manufacturer="dresden elektronik",
        model="RaspBee",
        chip_family=CHIP_DECONZ_CONBEE,
        adapter="deconz",
        transport="gpio_uart",
        default_baudrate=38400,
        patterns=("raspbee",),
        notes="dresden elektronik RaspBee (Raspberry Pi GPIO UART).",
    ),
    # --- Home Assistant / Nabu Casa ---
    CoordinatorSignature(
        sig_id="ha_connect_zbt2",
        manufacturer="Nabu Casa / Home Assistant",
        model="Home Assistant Connect ZBT-2",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=460800,
        vid_pids=("303a:4001",),
        patterns=("connect_zbt-2", "connect zbt-2", "zbt-2", "zbt_2", "zbt2", "303a:4001"),
        notes="Nabu Casa Connect ZBT-2 (SiLabs EFR32MG24, EmberZNet).",
    ),
    CoordinatorSignature(
        sig_id="ha_connect_zbt1",
        manufacturer="Nabu Casa / Home Assistant",
        model="Home Assistant Connect ZBT-1",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        patterns=("home_assistant_connect_zbt", "connect_zbt-1", "connect zbt-1", "zbt-1", "zbt_1", "zbt1"),
        notes="Nabu Casa Connect ZBT-1 (SiLabs EFR32MG21, EmberZNet).",
    ),
    CoordinatorSignature(
        sig_id="ha_skyconnect",
        manufacturer="Nabu Casa / Home Assistant",
        model="Home Assistant SkyConnect",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        patterns=("skyconnect", "nabu_casa_skyconnect"),
        notes="Home Assistant SkyConnect v1.0 (SiLabs EFR32MG21).",
    ),
    CoordinatorSignature(
        sig_id="ha_yellow",
        manufacturer="Nabu Casa / Home Assistant",
        model="Home Assistant Yellow (Radio)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="gpio_uart",
        default_baudrate=115200,
        patterns=("yellow", "ha_yellow", "home_assistant_yellow"),
        notes="Home Assistant Yellow onboard SiLabs MGM210P radio.",
    ),
    # --- SMLIGHT (USB, PoE RJ45 & Wi-Fi) ---
    CoordinatorSignature(
        sig_id="smlight_slzb_mr",
        manufacturer="SMLIGHT",
        model="SLZB-MRx (Multi-Radio)",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("slzb-mr4", "slzb-mr3", "slzb-mr2", "slzb-mr1", "slzb_mr"),
        notes="SMLIGHT Multi-Radio PoE/Wi-Fi/USB (CC2652P7 port 6638 + EFR32 port 7638).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_06mg24",
        manufacturer="SMLIGHT",
        model="SLZB-06Mg24",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("slzb-06mg24", "slzb_06mg24", "slzb06mg24"),
        notes="SMLIGHT SLZB-06Mg24 PoE RJ45 / Wi-Fi / USB (SiLabs EFR32MG24).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_06m",
        manufacturer="SMLIGHT",
        model="SLZB-06M",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("slzb-06m", "slzb_06m", "slzb06m"),
        notes="SMLIGHT SLZB-06M PoE RJ45 / Wi-Fi / USB (SiLabs EFR32MG21).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_06p10",
        manufacturer="SMLIGHT",
        model="SLZB-06P10",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("slzb-06p10", "slzb_06p10", "slzb06p10"),
        notes="SMLIGHT SLZB-06P10 PoE RJ45 / Wi-Fi / USB (TI CC2674P10).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_06p7",
        manufacturer="SMLIGHT",
        model="SLZB-06P7",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("slzb-06p7", "slzb_06p7", "slzb06p7"),
        notes="SMLIGHT SLZB-06P7 PoE RJ45 / Wi-Fi / USB (TI CC2652P7).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_06",
        manufacturer="SMLIGHT",
        model="SLZB-06",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("slzb-06", "slzb_06", "slzb06"),
        notes="SMLIGHT SLZB-06 PoE RJ45 / Wi-Fi / USB (TI CC2652P).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_07mg24",
        manufacturer="SMLIGHT",
        model="SLZB-07Mg24",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        patterns=("slzb-07mg24", "slzb_07mg24", "slzb07mg24"),
        notes="SMLIGHT SLZB-07Mg24 USB (SiLabs EFR32MG24).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_07p7",
        manufacturer="SMLIGHT",
        model="SLZB-07p7",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        patterns=("slzb-07p7", "slzb_07p7", "slzb07p7"),
        notes="SMLIGHT SLZB-07p7 USB (TI CC2652P7).",
    ),
    CoordinatorSignature(
        sig_id="smlight_slzb_07",
        manufacturer="SMLIGHT",
        model="SLZB-07",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        patterns=("slzb-07", "slzb_07", "slzb07", "smlight"),
        notes="SMLIGHT SLZB-07 USB (SiLabs EFR32MG21).",
    ),
    # --- ITEAD / SONOFF ---
    CoordinatorSignature(
        sig_id="sonoff_zbdongle_m",
        manufacturer="ITEAD / SONOFF",
        model="SONOFF Zigbee 3.0 USB Dongle-M (MG24)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        patterns=("zbdongle-m", "zbdongle_m", "dongle-m", "dongle_m", "sonoff_zigbee_3.0_usb_dongle_m"),
        notes="SONOFF ZBDongle-M (SiLabs EFR32MG24).",
    ),
    CoordinatorSignature(
        sig_id="sonoff_zbdongle_e",
        manufacturer="ITEAD / SONOFF",
        model="SONOFF Zigbee 3.0 USB Dongle Plus-E (V2)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        patterns=(
            "sonoff_zigbee_3.0_usb_dongle_plus_v2",
            "sonoff zigbee 3.0 usb dongle plus v2",
            "zbdongle-e",
            "zbdongle_e",
            "dongle_plus-e",
            "dongle-plus-e",
            "plus_v2",
        ),
        notes="SONOFF ZBDongle-E / Plus V2 (SiLabs EFR32MG21).",
    ),
    CoordinatorSignature(
        sig_id="sonoff_zbdongle_p",
        manufacturer="ITEAD / SONOFF",
        model="SONOFF Zigbee 3.0 USB Dongle Plus-P",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        patterns=(
            "sonoff_zigbee_3.0_usb_dongle_plus",
            "sonoff zigbee 3.0 usb dongle plus",
            "zbdongle-p",
            "zbdongle_p",
            "itead_sonoff",
        ),
        notes="SONOFF ZBDongle-P (TI CC2652P + CP2102N).",
    ),
    CoordinatorSignature(
        sig_id="sonoff_zbbridge",
        manufacturer="ITEAD / SONOFF",
        model="SONOFF ZBBridge / ZBBridge-P (Wi-Fi)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ezsp",
        transport="wifi",
        default_baudrate=115200,
        default_port=8888,
        patterns=("zbbridge-p", "zbbridge", "sonoff_zbbridge"),
        notes="SONOFF ZBBridge flashé Tasmota/ESPHome en Wi-Fi (port 8888).",
    ),
    # --- TubeZB (PoE RJ45 / Wi-Fi / USB) ---
    CoordinatorSignature(
        sig_id="tubezb_efr32",
        manufacturer="TubeZB",
        model="Tube's Zigbee Coordinator (EFR32 PoE/Wi-Fi)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=(
            "tube_zb_efr32",
            "tube-zb-efr32",
            "tubeszb_efr32",
            "tubeszb-efr32",
            "tubezb_efr32",
            "tubezb-efr32",
            "tubezb_mgm21",
            "tubezb-mgm21",
            "tubes_efr32",
            "tubes-efr32",
        ),
        notes="TubeZB EFR32MGM21 PoE / Wi-Fi (port 6638).",
    ),
    CoordinatorSignature(
        sig_id="tubezb_cc2652",
        manufacturer="TubeZB",
        model="Tube's Zigbee Coordinator (CC2652 PoE/Wi-Fi)",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("tube_zb", "tubeszb", "tubes-zb", "tubes_zb", "tubezb"),
        notes="TubeZB CC2652P/P2 PoE / Wi-Fi (port 6638).",
    ),
    # --- ZigStar (USB & UZG PoE/Wi-Fi) ---
    CoordinatorSignature(
        sig_id="zigstar_uzg01",
        manufacturer="ZigStar",
        model="ZigStar UZG-01 (PoE / Wi-Fi / USB)",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("uzg-01", "uzg_01", "uzg01", "zigstar_uzg", "zigstar_lan"),
        notes="ZigStar UZG-01 Universal Gateway (TI CC2652P7, RJ45 PoE / Wi-Fi / USB).",
    ),
    CoordinatorSignature(
        sig_id="zigstar_usb",
        manufacturer="ZigStar",
        model="ZigStar Stick v4 / Lily",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        patterns=("zigstar",),
        notes="ZigStar USB Stick (TI CC2652P).",
    ),
    # --- cod.m ---
    CoordinatorSignature(
        sig_id="codm_czc",
        manufacturer="cod.m",
        model="cod.m CZC-1.0 (PoE / USB)",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb_ethernet_wifi",
        default_baudrate=115200,
        default_port=6638,
        patterns=("czc-1", "czc_1", "codm", "cod.m"),
        notes="cod.m Zigbee Coordinator CZC-1.0 (TI CC2652P7).",
    ),
    # --- Electrolama & slaesh ---
    CoordinatorSignature(
        sig_id="electrolama_zzhp",
        manufacturer="Electrolama",
        model="zzhp / zzhp-lite",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        patterns=("zzhp",),
        notes="Electrolama zzhp (TI CC2652P).",
    ),
    CoordinatorSignature(
        sig_id="electrolama_zzh",
        manufacturer="Electrolama",
        model="zzh! (Zig-a-zig-ah!)",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        patterns=("zzh", "electrolama"),
        notes="Electrolama zzh! (TI CC2652R).",
    ),
    CoordinatorSignature(
        sig_id="slaesh_cc2652rb",
        manufacturer="slaesh",
        model="slaesh CC2652RB Stick",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        patterns=("slaesh",),
        notes="slaesh's iot stuff CC2652RB USB stick.",
    ),
    # --- Aeotec / Nortek / Bitron / Elelabs / Lidl ---
    CoordinatorSignature(
        sig_id="aeotec_zistick",
        manufacturer="Aeotec",
        model="Aeotec Zi-Stick (ZGA008)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        patterns=("aeotec", "zga008", "zi-stick"),
        notes="Aeotec Zi-Stick (SiLabs EFR32MG21).",
    ),
    CoordinatorSignature(
        sig_id="nortek_husbzb1",
        manufacturer="Nortek / GoControl",
        model="HUSBZB-1 (QuickStick Combo)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ezsp",
        transport="usb",
        default_baudrate=57600,
        vid_pids=("10c4:8a2a",),
        patterns=("husbzb", "hubz", "10c4:8a2a"),
        notes="Nortek HUSBZB-1 Zigbee + Z-Wave combo (SiLabs EM3581).",
    ),
    CoordinatorSignature(
        sig_id="bitron_av2010",
        manufacturer="Bitron Video / SMaBiT",
        model="AV2010/10 Zigbee USB Stick",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ezsp",
        transport="usb",
        default_baudrate=57600,
        vid_pids=("10c4:8b34",),
        patterns=("bitron", "av2010", "10c4:8b34"),
        notes="Bitron Video AV2010/10 (SiLabs EM3587).",
    ),
    CoordinatorSignature(
        sig_id="elelabs_popp",
        manufacturer="Elelabs / Popp",
        model="Elelabs / Popp Zigbee Adapter",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ezsp",
        transport="usb",
        default_baudrate=115200,
        patterns=("elelabs", "elu013", "elr023", "popp_zb"),
        notes="Elelabs ELU013 / ELR023 / Popp ZB-Stick (SiLabs EFR32MG13).",
    ),
    CoordinatorSignature(
        sig_id="lidl_silvercrest",
        manufacturer="Lidl / Silvercrest",
        model="Silvercrest Smart Home Gateway (Wi-Fi/LAN)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ezsp",
        transport="ethernet_wifi",
        default_baudrate=115200,
        default_port=8888,
        patterns=("silvercrest", "lidl_gw", "lidl-gw"),
        notes="Passerelle Lidl Silvercrest flashée (serial-over-TCP port 8888).",
    ),
    # --- ZiGate (USB & Wi-Fi & PiZiGate) ---
    CoordinatorSignature(
        sig_id="zigate_wifi",
        manufacturer="ZiGate",
        model="ZiGate WiFi",
        chip_family=CHIP_ZIGATE,
        adapter="zigate",
        transport="wifi",
        default_baudrate=115200,
        default_port=9999,
        patterns=("zigate_wifi", "zigate-wifi"),
        notes="ZiGate WiFi (port TCP 9999).",
    ),
    CoordinatorSignature(
        sig_id="zigate_usb",
        manufacturer="ZiGate",
        model="ZiGate USB / ZiGate+ V2 / PiZiGate",
        chip_family=CHIP_ZIGATE,
        adapter="zigate",
        transport="usb",
        default_baudrate=115200,
        patterns=("zigate", "pizigate", "jn5189", "jn5169"),
        notes="ZiGate (NXP JN5169 / JN5189).",
    ),
    # --- XGG / HamGeek / Generic TI & SiLabs ---
    CoordinatorSignature(
        sig_id="xgg_52pz2m",
        manufacturer="XGG / HamGeek",
        model="XGG 52PZ2M / CC2652P",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        patterns=("xgg", "52pz2m", "hamgeek"),
        notes="XGG / HamGeek CC2652P USB dongle.",
    ),
    CoordinatorSignature(
        sig_id="ti_cc2531",
        manufacturer="Texas Instruments",
        model="CC2531 USB Dongle",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        vid_pids=("0451:16a8",),
        patterns=("cc2531", "0451:16a8"),
        notes="Texas Instruments CC2531 (ancien modèle, capacité limitée).",
    ),
    CoordinatorSignature(
        sig_id="ti_generic",
        manufacturer="Texas Instruments",
        model="TI CC2652 / CC1352 / CC2538 (ZNP)",
        chip_family=CHIP_TI_ZNP,
        adapter="zstack",
        transport="usb",
        default_baudrate=115200,
        vid_pids=("0451:16c8",),
        patterns=("cc2652", "cc1352", "cc2538", "cc2674", "texas_instruments", "znp", "0451:16c8"),
        notes="Coordinateur générique Texas Instruments ZNP.",
    ),
    CoordinatorSignature(
        sig_id="silabs_generic",
        manufacturer="Silicon Labs",
        model="SiLabs EFR32 / Ember (CP210x)",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        vid_pids=("10c4:ea60",),
        patterns=("efr32", "mgm21", "mgm24", "ezsp", "ember", "silabs", "silicon_labs", "cp210", "10c4:ea60"),
        notes="Coordinateur Silicon Labs EZSP/Ember ou pont CP210x (vérifiez le modèle exact).",
    ),
    CoordinatorSignature(
        sig_id="ch9102_generic",
        manufacturer="WCH / Générique",
        model="Adaptateur USB-Série CH9102 / CH340",
        chip_family=CHIP_SILABS_EZSP,
        adapter="ember",
        transport="usb",
        default_baudrate=115200,
        vid_pids=("1a86:55d4", "1a86:7523"),
        patterns=("1a86:55d4", "1a86:7523", "ch9102", "ch340"),
        notes="Pont USB-Série WCH (souvent SONOFF ZBDongle-E ou ZiGate).",
    ),
    CoordinatorSignature(
        sig_id="pl2303_generic",
        manufacturer="Prolific / ZiGate",
        model="Adaptateur USB-Série PL2303",
        chip_family=CHIP_ZIGATE,
        adapter="zigate",
        transport="usb",
        default_baudrate=115200,
        vid_pids=("067b:2303",),
        patterns=("067b:2303", "pl2303"),
        notes="Pont USB-Série Prolific PL2303 (souvent ZiGate USB-TTL).",
    ),
)


@dataclass(slots=True)
class CoordinatorDevice:
    """Detected Zigbee coordinator hardware descriptor."""

    path: str
    name: str
    chip_family: str
    manufacturer: str = "Inconnu"
    model: str = "Coordinateur générique"
    adapter: str = "unknown"
    transport: str = "usb"
    baudrate: int = 115200
    vid_pid: str | None = None
    is_network: bool = False
    reachable: bool | None = None
    supports_ieee_write: bool = False
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "name": self.name,
            "manufacturer": self.manufacturer,
            "model": self.model,
            "chip_family": self.chip_family,
            "adapter": self.adapter,
            "transport": self.transport,
            "baudrate": self.baudrate,
            "vid_pid": self.vid_pid,
            "is_network": self.is_network,
            "reachable": self.reachable,
            "supports_ieee_write": self.supports_ieee_write,
            "notes": self.notes,
        }


def match_coordinator_signature(
    identifier: str, vid_pid: str | None = None, is_network: bool = False
) -> CoordinatorSignature | None:
    """Match a device path, USB description, socket URL, or VID:PID against the catalog."""
    lowered = identifier.lower()

    # Special case: ZiGate over socket://
    if is_network and "zigate" in lowered:
        for sig in COORDINATOR_SIGNATURES:
            if sig.sig_id == "zigate_wifi":
                return sig

    # 1. Exact pattern match (ordered most-specific first)
    for sig in COORDINATOR_SIGNATURES:
        if any(pat in lowered for pat in sig.patterns):
            return sig

    # 2. Fallback to USB VID:PID match
    if vid_pid:
        vp_norm = vid_pid.lower().strip()
        for sig in COORDINATOR_SIGNATURES:
            if vp_norm in sig.vid_pids:
                return sig

    return None


def identify_chip_family(identifier: str, vid_pid: str | None = None) -> str:
    """Infer coordinator chip family from device path, USB ID, VID:PID, or description."""
    sig = match_coordinator_signature(identifier, vid_pid=vid_pid)
    return sig.chip_family if sig else CHIP_UNKNOWN


def _supports_ieee_spoofing(chip_family: str) -> bool:
    """Return True if the chip family supports runtime/NVRAM IEEE address writing."""
    return chip_family in {CHIP_TI_ZNP, CHIP_SILABS_EZSP}


def _read_linux_vid_pid(tty_path: Path) -> str | None:
    """Read USB VID:PID from Linux `/sys/class/tty/<dev>/device` if available."""
    try:
        tty_name = tty_path.resolve().name
        sys_dev = Path(f"/sys/class/tty/{tty_name}/device")
        if not sys_dev.exists():
            return None
        cur = sys_dev.resolve()
        for _ in range(5):
            vid_file = cur / "idVendor"
            pid_file = cur / "idProduct"
            if vid_file.exists() and pid_file.exists():
                vid = vid_file.read_text(encoding="utf-8").strip().lower()
                pid = pid_file.read_text(encoding="utf-8").strip().lower()
                if vid and pid:
                    return f"{vid}:{pid}"
            if cur.parent == cur:
                break
            cur = cur.parent
    except OSError:
        return None
    return None


def _scan_serial_ports_sync() -> list[CoordinatorDevice]:
    """Scan `/dev/serial/by-id` and fallback `/dev/ttyUSB*` / `/dev/ttyACM*`."""
    found: list[CoordinatorDevice] = []
    seen_targets: set[str] = set()

    by_id = Path("/dev/serial/by-id")
    if by_id.exists() and by_id.is_dir():
        for entry in sorted(by_id.iterdir()):
            try:
                resolved = entry.resolve()
                target = str(resolved)
            except OSError:
                resolved = entry
                target = str(entry)
            seen_targets.add(target)
            vid_pid = _read_linux_vid_pid(resolved)
            sig = match_coordinator_signature(entry.name, vid_pid=vid_pid)
            chip = sig.chip_family if sig else CHIP_UNKNOWN
            found.append(
                CoordinatorDevice(
                    path=str(entry),
                    name=sig.model if sig else entry.name.replace("_", " "),
                    manufacturer=sig.manufacturer if sig else "Inconnu",
                    model=sig.model if sig else entry.name.replace("_", " "),
                    chip_family=chip,
                    adapter=sig.adapter if sig else "unknown",
                    transport=sig.transport if sig else "usb",
                    baudrate=sig.default_baudrate if sig else 115200,
                    vid_pid=vid_pid,
                    is_network=False,
                    supports_ieee_write=_supports_ieee_spoofing(chip),
                    notes=sig.notes if sig else "Détecté via /dev/serial/by-id",
                )
            )

    dev_dir = Path("/dev")
    if dev_dir.exists():
        for pattern in ("ttyUSB*", "ttyACM*", "ttyAMA*", "cu.usb*"):
            for entry in sorted(dev_dir.glob(pattern)):
                if str(entry) in seen_targets:
                    continue
                vid_pid = _read_linux_vid_pid(entry)
                sig = match_coordinator_signature(entry.name, vid_pid=vid_pid)
                chip = sig.chip_family if sig else CHIP_UNKNOWN
                found.append(
                    CoordinatorDevice(
                        path=str(entry),
                        name=sig.model if sig else entry.name,
                        manufacturer=sig.manufacturer if sig else "Inconnu",
                        model=sig.model if sig else entry.name,
                        chip_family=chip,
                        adapter=sig.adapter if sig else "unknown",
                        transport=sig.transport if sig else ("gpio_uart" if "AMA" in entry.name else "usb"),
                        baudrate=sig.default_baudrate if sig else 115200,
                        vid_pid=vid_pid,
                        is_network=False,
                        supports_ieee_write=_supports_ieee_spoofing(chip),
                        notes=sig.notes if sig else "Port série détecté",
                    )
                )
    return found


def normalize_socket_url(url: str) -> str | None:
    """Normalize `socket://host:port` or `tcp://host:port` into `socket://host:port`."""
    match = _SOCKET_RE.match(url.strip())
    if not match:
        return None
    host, port = match.groups()
    return f"socket://{host}:{port}"


async def async_probe_tcp_coordinator(
    host: str, port: int, timeout: float = 1.5
) -> bool:
    """Check whether a TCP/RJ45/Wi-Fi Zigbee coordinator port is reachable."""
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout
        )
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


def _collect_configured_socket_urls_sync(hass: Any) -> list[str]:
    """Collect configured `socket://` URLs from ZHA, Zigbee2MQTT, and migrator options."""
    urls: list[str] = []
    if hass is None:
        return urls

    # 1. ZHA config entries
    if hasattr(hass, "config_entries"):
        for entry in hass.config_entries.async_entries("zha"):
            port = (entry.data or {}).get("device", {}).get("path")
            if isinstance(port, str) and _SOCKET_RE.match(port.strip()):
                urls.append(port.strip())

        # 2. Zigbee Universal Migrator config/options
        for entry in hass.config_entries.async_entries("zigbee_migrator"):
            for src in (entry.options or {}, entry.data or {}):
                port = src.get("coordinator_port")
                if isinstance(port, str) and _SOCKET_RE.match(port.strip()):
                    urls.append(port.strip())
                extra = src.get("network_coordinators") or []
                if isinstance(extra, str):
                    extra = [x.strip() for x in extra.split(",") if x.strip()]
                for item in extra:
                    if isinstance(item, str) and _SOCKET_RE.match(item.strip()):
                        urls.append(item.strip())

    # 3. Zigbee2MQTT configuration.yaml
    if hasattr(hass, "config"):
        z2m_cfg = Path(hass.config.config_dir) / "zigbee2mqtt" / "configuration.yaml"
        if z2m_cfg.exists() and z2m_cfg.is_file():
            try:
                text = z2m_cfg.read_text(encoding="utf-8", errors="ignore")
                for match in _Z2M_PORT_RE.finditer(text):
                    candidate = match.group(1).strip()
                    if _SOCKET_RE.match(candidate):
                        urls.append(candidate)
            except OSError:
                pass

    return urls


def build_network_coordinator_device(
    url: str, reachable: bool | None = None, custom_label: str | None = None
) -> CoordinatorDevice | None:
    """Create a CoordinatorDevice descriptor from a `socket://` or `tcp://` URL."""
    norm = normalize_socket_url(url)
    if not norm:
        return None
    match = _SOCKET_RE.match(norm)
    assert match is not None
    host, port_str = match.groups()
    port = int(port_str)

    sig = match_coordinator_signature(norm, is_network=True)
    if sig is None:
        # Infer common network coordinator families by default port
        if port == 8888:
            chip = CHIP_SILABS_EZSP
            adapter = "ezsp"
            model = custom_label or f"Coordinateur Réseau Wi-Fi/LAN ({host}:{port})"
            manufacturer = "Réseau (Tasmota / ZBBridge / Silvercrest)"
            notes = "Port TCP 8888 typique ZBBridge / passerelle Wi-Fi flashée."
        elif port == 9999:
            chip = CHIP_ZIGATE
            adapter = "zigate"
            model = custom_label or f"ZiGate WiFi ({host}:{port})"
            manufacturer = "ZiGate"
            notes = "Port TCP 9999 typique ZiGate WiFi."
        else:
            chip = CHIP_TI_ZNP
            adapter = "zstack"
            model = custom_label or f"Coordinateur RJ45 / Wi-Fi ({host}:{port})"
            manufacturer = "Réseau (SLZB-06 / UZG-01 / TubeZB)"
            notes = f"Coordinateur réseau TCP socket ({host}:{port})."
        transport = "ethernet_wifi"
        baudrate = 115200
    else:
        chip = sig.chip_family
        adapter = sig.adapter
        model = custom_label or f"{sig.model} ({host}:{port})"
        manufacturer = sig.manufacturer
        transport = sig.transport
        baudrate = sig.default_baudrate
        notes = sig.notes

    return CoordinatorDevice(
        path=norm,
        name=model,
        manufacturer=manufacturer,
        model=model,
        chip_family=chip,
        adapter=adapter,
        transport=transport,
        baudrate=baudrate,
        is_network=True,
        reachable=reachable,
        supports_ieee_write=_supports_ieee_spoofing(chip),
        notes=notes,
    )


async def async_discover_coordinators(
    hass: Any = None,
    extra_socket_urls: list[str] | None = None,
    probe_network: bool = True,
) -> list[CoordinatorDevice]:
    """Discover local serial/USB and configured TCP/RJ45/Wi-Fi Zigbee coordinators."""
    if hass is not None:
        devices = await hass.async_add_executor_job(_scan_serial_ports_sync)
    else:
        devices = await asyncio.to_thread(_scan_serial_ports_sync)

    raw_urls = list(extra_socket_urls or [])
    raw_urls.extend(_collect_configured_socket_urls_sync(hass))

    seen_urls: set[str] = set()
    net_candidates: list[tuple[str, str, int]] = []
    for raw in raw_urls:
        norm = normalize_socket_url(raw)
        if not norm or norm in seen_urls:
            continue
        seen_urls.add(norm)
        match = _SOCKET_RE.match(norm)
        if match:
            net_candidates.append((norm, match.group(1), int(match.group(2))))

    if probe_network and net_candidates:
        probes = await asyncio.gather(
            *(async_probe_tcp_coordinator(host, port) for _u, host, port in net_candidates),
            return_exceptions=True,
        )
    else:
        probes = [None] * len(net_candidates)

    for (norm, _host, _port), probe_res in zip(net_candidates, probes):
        reachable = probe_res if isinstance(probe_res, bool) else None
        dev = build_network_coordinator_device(norm, reachable=reachable)
        if dev is not None:
            devices.append(dev)

    return devices


def get_signature_catalog_summary() -> list[dict[str, Any]]:
    """Return all known coordinator signatures for UI display/selection."""
    return [
        {
            "id": s.sig_id,
            "manufacturer": s.manufacturer,
            "model": s.model,
            "chip_family": s.chip_family,
            "adapter": s.adapter,
            "transport": s.transport,
            "default_baudrate": s.default_baudrate,
            "default_port": s.default_port,
            "vid_pids": list(s.vid_pids),
            "notes": s.notes,
        }
        for s in COORDINATOR_SIGNATURES
    ]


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
