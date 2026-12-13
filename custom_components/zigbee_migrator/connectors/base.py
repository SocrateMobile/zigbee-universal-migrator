"""Abstract base classes and shared helpers for Zigbee Migrator connectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

from ..models import PivotDevice, PivotNetwork

_LOGGER = logging.getLogger(__name__)


class ConnectorError(Exception):
    """Raised when a stack or hub connector encounters an operational error."""


class BaseConnector(ABC):
    """Shared base class providing non-blocking I/O and Supervisor helpers."""

    stack_id: str = "base"

    def __init__(self, hass: Any, config_dir: Path | None = None) -> None:
        self._hass = hass
        if config_dir is not None:
            self._config_dir = config_dir
        elif hass is not None and hasattr(hass, "config"):
            self._config_dir = Path(hass.config.config_dir)
        else:
            self._config_dir = Path("/config")

    async def _run_io(self, func: Any, *args: Any) -> Any:
        """Execute blocking I/O in Home Assistant's executor or thread pool."""
        if self._hass is not None:
            return await self._hass.async_add_executor_job(func, *args)
        return await asyncio.to_thread(func, *args)

    async def _read_json(self, path: Path) -> Any:
        def _read() -> Any:
            return json.loads(path.read_text(encoding="utf-8"))

        return await self._run_io(_read)

    async def _write_json_atomic(self, path: Path, data: Any) -> None:
        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            os.replace(tmp, path)

        await self._run_io(_write)

    async def _call_supervisor(
        self, method: str, endpoint: str, payload: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        """Call Home Assistant Supervisor REST API if running under HA OS / Supervised."""
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            return (0, {"error": "SUPERVISOR_TOKEN not available"})

        if self._hass is None:
            return (0, {"error": "Home Assistant instance not available"})

        try:
            from homeassistant.helpers.aiohttp_client import async_get_clientsession

            session = async_get_clientsession(self._hass)
            url = f"http://supervisor{endpoint}"
            headers = {"Authorization": f"Bearer {token}"}
            async with session.request(
                method, url, headers=headers, json=payload, timeout=30
            ) as resp:
                try:
                    body = await resp.json()
                except Exception:
                    body = {"text": await resp.text()}
                return (resp.status, body)
        except Exception as err:
            _LOGGER.warning("Supervisor API call %s %s failed: %s", method, endpoint, err)
            return (500, {"error": str(err)})


class BaseRadioConnector(BaseConnector):
    """Abstract connector for universal Zigbee radio stacks (ZHA, Z2M, deCONZ, ZiGate)."""

    @abstractmethod
    async def is_available(self) -> bool:
        """Return True if this stack's files or integration are present."""

    @abstractmethod
    async def stop_service(self) -> None:
        """Cleanly stop the Zigbee stack before reading/writing databases."""

    @abstractmethod
    async def start_service(self) -> None:
        """Start or reload the Zigbee stack after migration."""

    @abstractmethod
    async def extract_network(self) -> PivotNetwork:
        """Extract radio network credentials and node table into PivotNetwork."""

    @abstractmethod
    async def extract_devices(self) -> list[PivotDevice]:
        """Extract paired devices and associated HA entities into PivotDevice list."""

    @abstractmethod
    async def inject_network(self, network: PivotNetwork) -> None:
        """Write PivotNetwork credentials and node table into the target stack."""

    @abstractmethod
    async def inject_devices(self, devices: list[PivotDevice]) -> None:
        """Write device metadata (names, endpoints, quirks) into the target stack."""


class BaseHubConnector(BaseConnector):
    """Abstract connector for proprietary hubs and external boxes."""

    @abstractmethod
    async def extract_devices(self) -> list[PivotDevice]:
        """Extract devices, rooms, and entity metadata from the hub or export."""
