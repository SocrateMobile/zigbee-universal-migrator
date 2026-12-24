"""Unit tests for Zigbee coordinator hardware signatures and network discovery."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

import pytest

# Load coordinator_hw without requiring a full Home Assistant installation
PKG_ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "zigbee_migrator"
pkg = types.ModuleType("custom_components.zigbee_migrator")
pkg.__path__ = [str(PKG_ROOT)]
sys.modules.setdefault("custom_components", types.ModuleType("custom_components"))
sys.modules["custom_components.zigbee_migrator"] = pkg

for mod_name in ("const", "models", "coordinator_hw"):
    spec = importlib.util.spec_from_file_location(
        f"custom_components.zigbee_migrator.{mod_name}",
        PKG_ROOT / f"{mod_name}.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"custom_components.zigbee_migrator.{mod_name}"] = mod
    spec.loader.exec_module(mod)

from custom_components.zigbee_migrator.const import (  # noqa: E402
    CHIP_DECONZ_CONBEE,
    CHIP_SILABS_EZSP,
    CHIP_TI_ZNP,
    CHIP_ZIGATE,
)
from custom_components.zigbee_migrator.coordinator_hw import (  # noqa: E402
    build_network_coordinator_device,
    check_ieee_migration_compatibility,
    get_signature_catalog_summary,
    match_coordinator_signature,
    normalize_socket_url,
)


@pytest.mark.parametrize(
    ("identifier", "vid_pid", "expected_id", "expected_chip", "expected_adapter"),
    [
        # ConBee / RaspBee
        ("usb-dresden_elektronik_ConBee_III_DE1234-if00-port0", "0403:6015", "dresden_conbee_iii", CHIP_DECONZ_CONBEE, "deconz"),
        ("usb-dresden_elektronik_ingenieurtechnik_GmbH_ConBee_II_DE2456-if00", "1cf1:0030", "dresden_conbee_ii", CHIP_DECONZ_CONBEE, "deconz"),
        ("usb-dresden_elektronik_ConBee_DE001", None, "dresden_conbee_i", CHIP_DECONZ_CONBEE, "deconz"),
        ("RaspBee_II_ttyAMA0", None, "dresden_raspbee_ii", CHIP_DECONZ_CONBEE, "deconz"),
        # Home Assistant / Nabu Casa
        ("usb-Nabu_Casa_Home_Assistant_Connect_ZBT-2_1234", "303a:4001", "ha_connect_zbt2", CHIP_SILABS_EZSP, "ember"),
        ("usb-Nabu_Casa_Home_Assistant_Connect_ZBT-1_1234", "10c4:ea60", "ha_connect_zbt1", CHIP_SILABS_EZSP, "ember"),
        ("usb-Nabu_Casa_SkyConnect_v1.0_abcd-if00-port0", "10c4:ea60", "ha_skyconnect", CHIP_SILABS_EZSP, "ember"),
        # SONOFF (ordering: Plus V2 / ZBDongle-E MUST NOT match ZBDongle-P!)
        ("usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_V2_2023-if00", "1a86:55d4", "sonoff_zbdongle_e", CHIP_SILABS_EZSP, "ember"),
        ("usb-ITEAD_SONOFF_Zigbee_3.0_USB_Dongle_Plus_0001-if00-port0", "10c4:ea60", "sonoff_zbdongle_p", CHIP_TI_ZNP, "zstack"),
        ("usb-SONOFF_ZBDongle-M_2025-if00", None, "sonoff_zbdongle_m", CHIP_SILABS_EZSP, "ember"),
        # SMLIGHT (ordering: SLZB-06M / SLZB-06Mg24 MUST NOT match SLZB-06!)
        ("socket://slzb-06m.local:6638", None, "smlight_slzb_06m", CHIP_SILABS_EZSP, "ember"),
        ("socket://slzb-06mg24.local:6638", None, "smlight_slzb_06mg24", CHIP_SILABS_EZSP, "ember"),
        ("socket://slzb-06p7.local:6638", None, "smlight_slzb_06p7", CHIP_TI_ZNP, "zstack"),
        ("socket://slzb-06.local:6638", None, "smlight_slzb_06", CHIP_TI_ZNP, "zstack"),
        ("usb-SMLIGHT_SLZB-07p7-if00-port0", None, "smlight_slzb_07p7", CHIP_TI_ZNP, "zstack"),
        ("usb-SMLIGHT_SLZB-07-if00-port0", None, "smlight_slzb_07", CHIP_SILABS_EZSP, "ember"),
        ("socket://slzb-mr1.local:6638", None, "smlight_slzb_mr", CHIP_TI_ZNP, "zstack"),
        # Other USB & RJ45/Wi-Fi
        ("socket://zigstar-uzg-01.local:6638", None, "zigstar_uzg01", CHIP_TI_ZNP, "zstack"),
        ("socket://tubeszb-efr32.local:6638", None, "tubezb_efr32", CHIP_SILABS_EZSP, "ember"),
        ("usb-Electrolama_zzh-if00-port0", None, "electrolama_zzh", CHIP_TI_ZNP, "zstack"),
        ("usb-slaesh_s_iot_stuff_CC2652RB-if00", None, "slaesh_cc2652rb", CHIP_TI_ZNP, "zstack"),
        ("usb-Aeotec_Zi-Stick_ZGA008-if00", None, "aeotec_zistick", CHIP_SILABS_EZSP, "ember"),
        ("usb-Silicon_Labs_HubZ_Smart_Home_Controller", "10c4:8a2a", "nortek_husbzb1", CHIP_SILABS_EZSP, "ezsp"),
        ("usb-ZiGate_USB-TTL-if00", None, "zigate_usb", CHIP_ZIGATE, "zigate"),
        # VID:PID fallback when path is generic
        ("/dev/ttyACM0", "1cf1:0030", "dresden_conbee_ii", CHIP_DECONZ_CONBEE, "deconz"),
        ("/dev/ttyUSB0", "0451:16a8", "ti_cc2531", CHIP_TI_ZNP, "zstack"),
    ],
)
def test_coordinator_signature_matching(
    identifier: str,
    vid_pid: str | None,
    expected_id: str,
    expected_chip: str,
    expected_adapter: str,
) -> None:
    sig = match_coordinator_signature(identifier, vid_pid=vid_pid)
    assert sig is not None
    assert sig.sig_id == expected_id
    assert sig.chip_family == expected_chip
    assert sig.adapter == expected_adapter


def test_network_coordinator_url_normalization_and_defaults() -> None:
    assert normalize_socket_url("tcp://192.168.1.50:6638") == "socket://192.168.1.50:6638"
    assert normalize_socket_url("socket://slzb-06.local:6638") == "socket://slzb-06.local:6638"
    assert normalize_socket_url("http://192.168.1.50:6638") is None

    dev_slzb = build_network_coordinator_device("socket://192.168.1.40:6638", reachable=True)
    assert dev_slzb is not None
    assert dev_slzb.is_network is True
    assert dev_slzb.reachable is True
    assert dev_slzb.chip_family == CHIP_TI_ZNP

    dev_zbbridge = build_network_coordinator_device("socket://192.168.1.41:8888", reachable=False)
    assert dev_zbbridge is not None
    assert dev_zbbridge.chip_family == CHIP_SILABS_EZSP
    assert dev_zbbridge.adapter == "ezsp"

    dev_zigate = build_network_coordinator_device("socket://192.168.1.42:9999")
    assert dev_zigate is not None
    assert dev_zigate.chip_family == CHIP_ZIGATE


def test_catalog_and_ieee_compatibility() -> None:
    catalog = get_signature_catalog_summary()
    assert len(catalog) >= 25
    compat = check_ieee_migration_compatibility(
        CHIP_DECONZ_CONBEE, CHIP_TI_ZNP, "00:21:2e:ff:ff:01:02:03"
    )
    assert compat["supports_ieee_write"] is True
    assert compat["same_chip_family"] is False
    assert compat["warnings"]
    assert compat["guidance"]
