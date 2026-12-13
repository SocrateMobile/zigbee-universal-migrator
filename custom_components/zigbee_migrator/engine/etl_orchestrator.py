"""Main ETL Orchestrator for Zigbee Universal Migrator.

Coordinates: Snapshot -> Stop -> Extract -> Transform (+2500 frame_counter) ->
Inject -> Generate Quirks -> Start -> Remap Registries -> Report,
with automatic atomic rollback on failure.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..backup_manager import BackupManager
from ..connectors import (
    BaseRadioConnector,
    ConnectorError,
    DeconzConnector,
    ExternalBoxImporter,
    ProprietaryHubConnector,
    Z2MConnector,
    ZHAConnector,
    ZiGateConnector,
)
from ..const import (
    DEFAULT_FRAME_COUNTER_MARGIN,
    EVENT_MIGRATION_PROGRESS,
    STACK_DECONZ,
    STACK_DOMOTICZ,
    STACK_IOBROKER,
    STACK_JEEDOM_Z2M,
    STACK_JEEDOM_ZIGBEE,
    STACK_Z2M,
    STACK_ZHA,
    STACK_ZIGATE,
)
from ..crypto_utils import (
    async_decrypt_bundle_from_file,
    async_encrypt_bundle_to_file,
)
from ..models import MigrationBundle, MigrationReport, PivotDevice, PivotNetwork
from .quirk_generator import QuirkGenerator
from .registry_mapper import RegistryMapper

_LOGGER = logging.getLogger(__name__)


class ETLOrchestrator:
    """Orchestrates full Zigbee network & entity migrations safely."""

    def __init__(self, hass: Any, config_dir: Path | None = None) -> None:
        self._hass = hass
        if config_dir is not None:
            self._config_dir = config_dir
        elif hass is not None and hasattr(hass, "config"):
            self._config_dir = Path(hass.config.config_dir)
        else:
            self._config_dir = Path("/config")

        self._backup_mgr = BackupManager(hass, self._config_dir)
        self._mapper = RegistryMapper(hass, self._config_dir)
        self._quirk_gen = QuirkGenerator(hass, self._config_dir)

    def get_radio_connector(self, stack: str) -> BaseRadioConnector:
        """Instantiate the appropriate BaseRadioConnector for `stack`."""
        if stack == STACK_ZHA:
            return ZHAConnector(self._hass, self._config_dir)
        if stack == STACK_Z2M:
            return Z2MConnector(self._hass, self._config_dir)
        if stack == STACK_DECONZ:
            return DeconzConnector(self._hass, self._config_dir)
        if stack == STACK_ZIGATE:
            return ZiGateConnector(self._hass, self._config_dir)
        raise ConnectorError(f"Unsupported radio stack: {stack}")

    def _emit_progress(self, stage: str, detail: str, percent: int) -> None:
        if self._hass is not None:
            self._hass.bus.async_fire(
                EVENT_MIGRATION_PROGRESS,
                {"stage": stage, "detail": detail, "percent": percent},
            )

    async def async_export_encrypted_bundle(
        self,
        source_stack: str,
        output_path: Path,
        password: str,
        frame_counter_margin: int = DEFAULT_FRAME_COUNTER_MARGIN,
        external_archive_path: Path | None = None,
    ) -> dict[str, Any]:
        """Extract network + devices and write an encrypted `.zbmig` package."""
        self._emit_progress("extract", f"Extracting from {source_stack}", 20)

        if source_stack in (
            STACK_JEEDOM_ZIGBEE,
            STACK_JEEDOM_Z2M,
            STACK_DOMOTICZ,
            STACK_IOBROKER,
        ):
            if external_archive_path is None:
                raise ConnectorError("external_archive_path is required for box imports")
            importer = ExternalBoxImporter(
                self._hass, source_stack, external_archive_path, self._config_dir
            )
            bundle = await importer.extract_bundle()
        else:
            connector = self.get_radio_connector(source_stack)
            network = await connector.extract_network()
            devices = await connector.extract_devices()
            bundle = MigrationBundle(
                network=network,
                devices=devices,
                source_host=source_stack,
            )

        if bundle.network is not None:
            bundle.network = bundle.network.bump_frame_counters(frame_counter_margin)

        self._emit_progress("encrypt", f"Encrypting bundle to {output_path.name}", 75)
        written_path = await async_encrypt_bundle_to_file(
            self._hass, bundle, output_path, password
        )
        self._emit_progress("complete", "Export complete", 100)

        return {
            "path": str(written_path),
            "device_count": len(bundle.devices),
            "has_network": bundle.network is not None,
            "channel": bundle.network.channel if bundle.network else None,
            "pan_id": bundle.network.pan_id if bundle.network else None,
        }

    async def async_import_encrypted_bundle(
        self,
        bundle_path: Path,
        password: str,
        target_stack: str,
        frame_counter_margin: int = DEFAULT_FRAME_COUNTER_MARGIN,
        auto_generate_quirks: bool = True,
        remap_entities: bool = True,
    ) -> MigrationReport:
        """Decrypt a `.zbmig` package and inject it into `target_stack` with rollback."""
        bundle = await async_decrypt_bundle_from_file(self._hass, bundle_path, password)
        return await self._execute_injection_pipeline(
            source_stack=bundle.source_host or "zbmig_archive",
            target_stack=target_stack,
            network=bundle.network,
            devices=bundle.devices,
            frame_counter_margin=frame_counter_margin,
            auto_generate_quirks=auto_generate_quirks,
            remap_entities=remap_entities,
        )

    async def async_migrate_stack(
        self,
        source_stack: str,
        target_stack: str,
        frame_counter_margin: int = DEFAULT_FRAME_COUNTER_MARGIN,
        auto_generate_quirks: bool = True,
        remap_entities: bool = True,
        external_archive_path: Path | None = None,
        selected_device_ids: list[str] | None = None,
    ) -> MigrationReport:
        """Perform a full or partial local stack-to-stack migration."""
        self._emit_progress("backup", "Creating pre-migration snapshot", 5)
        snapshot_dir = await self._backup_mgr.async_create_snapshot(
            label=f"{source_stack}_to_{target_stack}"
        )

        network: PivotNetwork | None = None
        devices: list[PivotDevice] = []
        src_connector: BaseRadioConnector | None = None
        source_stopped = False

        try:
            self._emit_progress("extract", f"Extracting from {source_stack}", 20)
            if source_stack in (
                STACK_JEEDOM_ZIGBEE,
                STACK_JEEDOM_Z2M,
                STACK_DOMOTICZ,
                STACK_IOBROKER,
            ):
                if external_archive_path is None:
                    raise ConnectorError("external_archive_path is required")
                importer = ExternalBoxImporter(
                    self._hass, source_stack, external_archive_path, self._config_dir
                )
                bundle = await importer.extract_bundle()
                network = bundle.network
                devices = bundle.devices
            else:
                src_connector = self.get_radio_connector(source_stack)
                # For deCONZ stop first to unlock SQLite; for ZHA/Z2M extract live before stopping
                if source_stack == STACK_DECONZ:
                    await src_connector.stop_service()
                    source_stopped = True
                network = await src_connector.extract_network()
                devices = await src_connector.extract_devices()
                if not source_stopped:
                    await src_connector.stop_service()
                    source_stopped = True

            if selected_device_ids is not None:
                devices = self._filter_devices(devices, selected_device_ids)
                if network is not None:
                    selected_ieees = {d.ieee_address for d in devices if d.ieee_address}
                    network.devices_network_table = [
                        n
                        for n in network.devices_network_table
                        if n.is_coordinator or n.ieee_address in selected_ieees
                    ]

            return await self._execute_injection_pipeline(
                source_stack=source_stack,
                target_stack=target_stack,
                network=network,
                devices=devices,
                frame_counter_margin=frame_counter_margin,
                auto_generate_quirks=auto_generate_quirks,
                remap_entities=remap_entities,
                existing_snapshot=snapshot_dir,
                is_partial=(selected_device_ids is not None),
            )
        except Exception as err:
            _LOGGER.exception("Migration %s -> %s failed, rolling back", source_stack, target_stack)
            await self._backup_mgr.async_rollback(snapshot_dir)
            if source_stopped and src_connector is not None:
                try:
                    await src_connector.start_service()
                except Exception:
                    pass
            return MigrationReport(
                success=False,
                source_stack=source_stack,
                target_stack=target_stack,
                backup_path=str(snapshot_dir),
                errors=[str(err)],
            )

    async def _execute_injection_pipeline(
        self,
        source_stack: str,
        target_stack: str,
        network: PivotNetwork | None,
        devices: list[PivotDevice],
        frame_counter_margin: int,
        auto_generate_quirks: bool,
        remap_entities: bool,
        existing_snapshot: Path | None = None,
        is_partial: bool = False,
    ) -> MigrationReport:
        snapshot_dir = existing_snapshot or await self._backup_mgr.async_create_snapshot(
            label=f"inject_{target_stack}"
        )
        tgt_connector = self.get_radio_connector(target_stack)
        generated_quirks: list[str] = []
        warnings: list[str] = []

        try:
            self._emit_progress("stop_target", f"Stopping {target_stack}", 40)
            await tgt_connector.stop_service()

            target_has_network = await tgt_connector.is_available()
            if is_partial and target_has_network:
                warnings.append(
                    f"Mode partiel : le réseau Zigbee existant de {target_stack} a été préservé "
                    "pour ne pas perdre vos appareils déjà appairés. Pensez à ré-appairer "
                    "uniquement le(s) appareil(s) migré(s) sur la cible."
                )
            elif network is not None:
                self._emit_progress(
                    "transform",
                    f"Applying +{frame_counter_margin} frame_counter safety margin",
                    50,
                )
                safe_network = network.bump_frame_counters(frame_counter_margin)
                self._emit_progress("inject_network", f"Injecting network into {target_stack}", 60)
                await tgt_connector.inject_network(safe_network)
            else:
                warnings.append(
                    "No radio network key available in source; devices will require re-pairing."
                )

            self._emit_progress("inject_devices", f"Injecting {len(devices)} devices", 70)
            await tgt_connector.inject_devices(devices)

            if auto_generate_quirks:
                self._emit_progress("quirks", "Generating custom quirks/converters", 80)
                gen_files, q_warnings = await self._generate_quirks_for_devices(
                    devices, target_stack
                )
                generated_quirks.extend(gen_files)
                warnings.extend(q_warnings)

            self._emit_progress("start_target", f"Starting {target_stack}", 88)
            await tgt_connector.start_service()

            if remap_entities and self._hass is not None:
                self._emit_progress("remap", "Remapping HA entity & device registries", 95)
                report = await self._mapper.async_remap_devices(
                    source_devices=devices,
                    target_stack=target_stack,
                    source_stack=source_stack,
                    backup_path=str(snapshot_dir),
                )
            else:
                report = MigrationReport(
                    success=True,
                    source_stack=source_stack,
                    target_stack=target_stack,
                    backup_path=str(snapshot_dir),
                )

            report.generated_quirks.extend(generated_quirks)
            report.warnings.extend(warnings)
            self._emit_progress("complete", "Migration finished", 100)
            return report
        except Exception as err:
            _LOGGER.exception("Injection into %s failed; rolling back", target_stack)
            await self._backup_mgr.async_rollback(snapshot_dir)
            return MigrationReport(
                success=False,
                source_stack=source_stack,
                target_stack=target_stack,
                backup_path=str(snapshot_dir),
                errors=[str(err)],
                warnings=warnings,
            )

    async def _generate_quirks_for_devices(
        self, devices: list[PivotDevice], target_stack: str
    ) -> tuple[list[str], list[str]]:
        """Generate ZHA Quirks v2 or Z2M External Converters for devices that need them."""
        generated: list[str] = []
        warnings: list[str] = []
        for dev in devices:
            if not dev.quirk_spec or not (
                dev.quirk_spec.uses_tuya_ef00 or dev.quirk_spec.data_points
            ):
                continue
            if target_stack == STACK_ZHA:
                path = await self._quirk_gen.async_generate_zha_quirk(dev.quirk_spec)
                generated.append(str(path))
            elif target_stack == STACK_Z2M:
                path = await self._quirk_gen.async_generate_z2m_converter(dev.quirk_spec)
                generated.append(str(path))
            elif target_stack == STACK_DECONZ:
                warnings.append(
                    f"Appareil {dev.manufacturer} {dev.model} (Tuya 0xEF00) : "
                    "un fichier DDF deCONZ manuel peut être requis."
                )
        return (generated, warnings)

    @staticmethod
    def _filter_devices(
        devices: list[PivotDevice], selected_device_ids: list[str] | None
    ) -> list[PivotDevice]:
        """Filter devices by `internal_id` or `ieee_address` when partial selection is active."""
        if selected_device_ids is None:
            return devices
        wanted = {str(x).strip().lower() for x in selected_device_ids}
        return [
            d
            for d in devices
            if d.internal_id.strip().lower() in wanted
            or (d.ieee_address and d.ieee_address.strip().lower() in wanted)
        ]

    async def async_list_source_devices(
        self,
        source_stack: str,
        external_archive_path: Path | None = None,
    ) -> list[PivotDevice]:
        """Extract source devices without stopping services for preview/partial selection."""
        if source_stack in (
            STACK_JEEDOM_ZIGBEE,
            STACK_JEEDOM_Z2M,
            STACK_DOMOTICZ,
            STACK_IOBROKER,
        ):
            if external_archive_path is None:
                raise ConnectorError("Chemin d'archive externe requis pour cet import.")
            importer = ExternalBoxImporter(
                self._hass, source_stack, external_archive_path, self._config_dir
            )
            return await importer.extract_devices()
        if source_stack in (STACK_ZHA, STACK_Z2M, STACK_DECONZ, STACK_ZIGATE):
            conn = self.get_radio_connector(source_stack)
            return await conn.extract_devices()
        hub_conn = ProprietaryHubConnector(self._hass, domains=[source_stack])
        return await hub_conn.extract_devices()

    async def async_prepare_conversions(
        self,
        source_stack: str,
        target_stack: str,
        external_archive_path: Path | None = None,
        selected_device_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Step 4 of Guided Mode: analyze source devices & generate target quirks/converters."""
        if source_stack == target_stack:
            raise ConnectorError(
                f"La pile source et la pile cible ne peuvent pas être identiques ({source_stack})."
            )

        mode = (
            "radio_etl"
            if source_stack
            in (
                STACK_JEEDOM_ZIGBEE,
                STACK_JEEDOM_Z2M,
                STACK_DOMOTICZ,
                STACK_IOBROKER,
                STACK_ZHA,
                STACK_Z2M,
                STACK_DECONZ,
                STACK_ZIGATE,
            )
            else "proprietary_guided_pairing"
        )
        devices = await self.async_list_source_devices(
            source_stack, external_archive_path
        )
        devices = self._filter_devices(devices, selected_device_ids)

        generated_files, warnings = await self._generate_quirks_for_devices(
            devices, target_stack
        )
        return {
            "source_stack": source_stack,
            "target_stack": target_stack,
            "mode": mode,
            "devices_analyzed": len(devices),
            "generated_files": generated_files,
            "native_devices_count": max(0, len(devices) - len(generated_files)),
            "warnings": warnings,
        }
