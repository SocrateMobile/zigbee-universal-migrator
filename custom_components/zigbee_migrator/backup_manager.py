"""Automatic timestamped snapshot and atomic rollback manager."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import shutil
from typing import Any

from .const import BACKUP_DIR_NAME

_LOGGER = logging.getLogger(__name__)


class BackupError(Exception):
    """Raised when snapshot creation or rollback fails."""


class BackupManager:
    """Manages pre-migration snapshots in `/config/.storage/zigbee_migrator_backups/`."""

    def __init__(self, hass: Any, config_dir: Path | None = None) -> None:
        self._hass = hass
        if config_dir is not None:
            self._config_dir = config_dir
        elif hass is not None and hasattr(hass, "config"):
            self._config_dir = Path(hass.config.config_dir)
        else:
            self._config_dir = Path("/config")
        self._backup_root = self._config_dir / ".storage" / BACKUP_DIR_NAME

    @property
    def backup_root(self) -> Path:
        """Return the root directory where snapshots are stored."""
        return self._backup_root

    async def _run_io(self, func: Any, *args: Any) -> Any:
        if self._hass is not None:
            return await self._hass.async_add_executor_job(func, *args)
        return await asyncio.to_thread(func, *args)

    def _default_candidate_paths(self) -> list[Path]:
        """Return standard Zigbee & HA registry paths to snapshot if present."""
        return [
            self._config_dir / "zigbee.db",
            self._config_dir / "zigbee.db-wal",
            self._config_dir / "zigbee.db-shm",
            self._config_dir / "zigate.json",
            self._config_dir / "configuration.yaml",
            self._config_dir / "zigbee2mqtt" / "database.db",
            self._config_dir / "zigbee2mqtt" / "coordinator_backup.json",
            self._config_dir / "zigbee2mqtt" / "configuration.yaml",
            self._config_dir / "zigbee2mqtt" / "state.json",
            self._config_dir / ".storage" / "core.entity_registry",
            self._config_dir / ".storage" / "core.device_registry",
            self._config_dir / ".storage" / "core.area_registry",
            self._config_dir / ".storage" / "core.config_entries",
        ]

    def _create_snapshot_sync(
        self, label: str, extra_paths: list[Path] | None = None
    ) -> Path:
        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        safe_label = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in label)
        snapshot_dir = self._backup_root / f"{timestamp}_{safe_label}"
        snapshot_dir.mkdir(parents=True, exist_ok=True)

        candidates = list(self._default_candidate_paths())
        if extra_paths:
            candidates.extend(extra_paths)

        manifest: dict[str, Any] = {
            "created_at": datetime.now(UTC).isoformat(),
            "label": label,
            "files": [],
        }

        seen: set[Path] = set()
        for src in candidates:
            resolved = src.resolve() if src.exists() else src
            if resolved in seen or not src.exists() or not src.is_file():
                continue
            seen.add(resolved)
            try:
                rel = src.relative_to(self._config_dir)
            except ValueError:
                rel = Path("external") / src.name
            dst = snapshot_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            manifest["files"].append(
                {
                    "original_path": str(src),
                    "relative_backup_path": str(rel),
                    "size_bytes": src.stat().st_size,
                }
            )

        manifest_path = snapshot_dir / "snapshot_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return snapshot_dir

    async def async_create_snapshot(
        self, label: str = "pre_migration", extra_paths: list[Path] | None = None
    ) -> Path:
        """Create a timestamped snapshot of Zigbee databases and HA registries."""
        snapshot_dir = await self._run_io(
            self._create_snapshot_sync, label, extra_paths
        )
        _LOGGER.info("Created pre-migration snapshot at %s", snapshot_dir)
        return snapshot_dir

    def _rollback_snapshot_sync(self, snapshot_dir: Path) -> list[str]:
        manifest_path = snapshot_dir / "snapshot_manifest.json"
        if not manifest_path.exists():
            raise BackupError(f"Snapshot manifest missing in {snapshot_dir}")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        restored: list[str] = []
        for entry in manifest.get("files", []):
            src = snapshot_dir / entry["relative_backup_path"]
            dst = Path(entry["original_path"])
            if not src.exists():
                _LOGGER.warning("Backup file missing during rollback: %s", src)
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst.with_suffix(dst.suffix + ".rollback_tmp")
            shutil.copy2(src, tmp_dst)
            os.replace(tmp_dst, dst)
            restored.append(str(dst))
        return restored

    async def async_rollback(self, snapshot_dir: Path) -> list[str]:
        """Atomically restore all files from a snapshot directory."""
        restored = await self._run_io(self._rollback_snapshot_sync, snapshot_dir)
        _LOGGER.warning(
            "Rolled back %d files from snapshot %s", len(restored), snapshot_dir
        )
        return restored

    def _list_snapshots_sync(self) -> list[dict[str, Any]]:
        if not self._backup_root.exists():
            return []
        snapshots: list[dict[str, Any]] = []
        for item in sorted(self._backup_root.iterdir(), reverse=True):
            if not item.is_dir():
                continue
            manifest_path = item / "snapshot_manifest.json"
            if manifest_path.exists():
                try:
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                    snapshots.append(
                        {
                            "path": str(item),
                            "name": item.name,
                            "created_at": data.get("created_at"),
                            "label": data.get("label"),
                            "file_count": len(data.get("files", [])),
                        }
                    )
                except Exception:
                    continue
        return snapshots

    async def async_list_snapshots(self) -> list[dict[str, Any]]:
        """List available snapshots newest-first."""
        return await self._run_io(self._list_snapshots_sync)
