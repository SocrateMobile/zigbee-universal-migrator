"""Constants for the Zigbee Universal Migrator integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "zigbee_migrator"
VERSION: Final = "1.4.0"

# Storage & Paths
BACKUP_DIR_NAME: Final = "zigbee_migrator_backups"
CUSTOM_ZHA_QUIRKS_DIR: Final = "custom_zha_quirks"
Z2M_DIR_NAME: Final = "zigbee2mqtt"
Z2M_EXTERNAL_CONVERTERS_DIR: Final = "external_converters"

# Zigbee Protocol & Security Constants
FRAME_COUNTER_SAFETY_MARGIN: Final = 2500
OPEN_ZIGBEE_BACKUP_FORMAT: Final = "zigpy/open-coordinator-backup"
OPEN_ZIGBEE_BACKUP_VERSION: Final = 1
ZBMIG_FILE_MAGIC: Final = b"ZBMIG1\x00\x00"
ZBMIG_KDF_ITERATIONS: Final = 480_000

# Stack Identifiers
STACK_ZHA: Final = "zha"
STACK_Z2M: Final = "zigbee2mqtt"
STACK_DECONZ: Final = "deconz"
STACK_ZIGATE: Final = "zigate"
STACK_JEEDOM_ZIGBEE: Final = "jeedom_zigbee"
STACK_JEEDOM_Z2M: Final = "jeedom_z2m"
STACK_DOMOTICZ: Final = "domoticz"
STACK_IOBROKER: Final = "iobroker"

UNIVERSAL_STACKS: Final[tuple[str, ...]] = (
    STACK_ZHA,
    STACK_Z2M,
    STACK_DECONZ,
    STACK_ZIGATE,
    STACK_JEEDOM_ZIGBEE,
    STACK_JEEDOM_Z2M,
    STACK_DOMOTICZ,
    STACK_IOBROKER,
)

PROPRIETARY_HUB_DOMAINS: Final[tuple[str, ...]] = (
    "hue",
    "xiaomi_miio",
    "aqara",
    "homekit_controller",
    "tuya",
    "localtuya",
    "tuya_local",
    "tradfri",
    "dirigera",
    "sonoff",
    "netatmo",
    "hubitat",
    "smartthings",
)

# Tuya 0xEF00 Cluster & DataPoint Types
TUYA_CLUSTER_ID: Final = 0xEF00
TUYA_DP_TYPE_RAW: Final = 0x00
TUYA_DP_TYPE_BOOL: Final = 0x01
TUYA_DP_TYPE_VALUE: Final = 0x02
TUYA_DP_TYPE_STRING: Final = 0x03
TUYA_DP_TYPE_ENUM: Final = 0x04
TUYA_DP_TYPE_BITMAP: Final = 0x05

TUYA_DP_TYPE_NAMES: Final[dict[int, str]] = {
    TUYA_DP_TYPE_RAW: "raw",
    TUYA_DP_TYPE_BOOL: "bool",
    TUYA_DP_TYPE_VALUE: "value",
    TUYA_DP_TYPE_STRING: "string",
    TUYA_DP_TYPE_ENUM: "enum",
    TUYA_DP_TYPE_BITMAP: "bitmap",
}

# Coordinator Chip Families
CHIP_TI_ZNP: Final = "ti_znp"
CHIP_SILABS_EZSP: Final = "silabs_ezsp"
CHIP_DECONZ_CONBEE: Final = "deconz_conbee"
CHIP_ZIGATE: Final = "zigate"
CHIP_UNKNOWN: Final = "unknown"

# Supervisor Add-on Slugs
Z2M_ADDON_SLUG: Final = "45df7312_zigbee2mqtt"
DECONZ_ADDON_SLUG: Final = "core_deconz"

# Config Entry & Options Keys
CONF_SOURCE_STACK: Final = "source_stack"
CONF_TARGET_STACK: Final = "target_stack"
CONF_COORDINATOR_PORT: Final = "coordinator_port"
CONF_CUSTOM_COORDINATOR_URL: Final = "custom_coordinator_url"
CONF_NETWORK_COORDINATORS: Final = "network_coordinators"
CONF_BAUDRATE: Final = "baudrate"
CONF_FRAME_COUNTER_MARGIN: Final = "frame_counter_margin"
CONF_LEGACY_SUFFIX: Final = "legacy_suffix"
CONF_AUTO_GENERATE_QUIRKS: Final = "auto_generate_quirks"
CONF_KEEP_LEGACY_ENTITIES: Final = "keep_legacy_entities"
CONF_AUTO_BACKUP_BEFORE_MIGRATE: Final = "auto_backup_before_migrate"
CONF_AUTO_UPDATE_COORDINATOR_PORT: Final = "auto_update_coordinator_port"

DEFAULT_FRAME_COUNTER_MARGIN: Final = FRAME_COUNTER_SAFETY_MARGIN
DEFAULT_LEGACY_SUFFIX: Final = "_legacy"
DEFAULT_BAUDRATE: Final = 115200

# Services
SERVICE_EXPORT_NETWORK: Final = "export_network"
SERVICE_IMPORT_NETWORK: Final = "import_network"
SERVICE_REMAP_ENTITIES: Final = "remap_entities"
SERVICE_GENERATE_QUIRK: Final = "generate_quirk"
SERVICE_START_DP_SNIFFER: Final = "start_dp_sniffer"

# WebSocket Event Types
EVENT_MIGRATION_PROGRESS: Final = f"{DOMAIN}_migration_progress"
EVENT_PAIRING_MATCH: Final = f"{DOMAIN}_pairing_match"
EVENT_DP_SNIFFED: Final = f"{DOMAIN}_dp_sniffed"
