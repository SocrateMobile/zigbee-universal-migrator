"""Authenticated HTTP endpoints for PC/Mac ZIP backup download and restore."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant

from .backup_manager import BackupError, BackupManager
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class ZigbeeBackupDownloadView(HomeAssistantView):
    """Download a complete ZIP backup of all Zigbee integrations to PC/Mac."""

    url = "/api/zigbee_migrator/backup/download"
    name = "api:zigbee_migrator:backup_download"
    requires_auth = True

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        user = request.get("hass_user")
        if user is not None and not user.is_admin:
            return web.json_response({"error": "Admin access required"}, status=403)

        backup_mgr: BackupManager | None = hass.data.get(DOMAIN, {}).get("backup_manager")
        if backup_mgr is None:
            return web.json_response({"error": "Integration not initialized"}, status=503)

        filename, zip_bytes = await backup_mgr.async_create_pc_backup_zip("pc_download")
        return web.Response(
            body=zip_bytes,
            status=200,
            headers={
                "Content-Type": "application/zip",
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )


class ZigbeeBackupRestoreView(HomeAssistantView):
    """Upload a PC/Mac ZIP backup and atomically restore Zigbee configurations."""

    url = "/api/zigbee_migrator/backup/restore"
    name = "api:zigbee_migrator:backup_restore"
    requires_auth = True

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        user = request.get("hass_user")
        if user is not None and not user.is_admin:
            return web.json_response({"error": "Admin access required"}, status=403)

        backup_mgr: BackupManager | None = hass.data.get(DOMAIN, {}).get("backup_manager")
        if backup_mgr is None:
            return web.json_response({"error": "Integration not initialized"}, status=503)

        zip_bytes = b""
        content_type = request.content_type or ""
        if "multipart/form-data" in content_type:
            reader = await request.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "file" or part.filename:
                    zip_bytes = await part.read(decode=False)
                    break
        else:
            zip_bytes = await request.read()

        if not zip_bytes:
            return web.json_response({"error": "Empty or missing ZIP file"}, status=400)

        try:
            result = await backup_mgr.async_restore_pc_backup_zip(zip_bytes)
        except BackupError as err:
            return web.json_response({"error": str(err)}, status=400)
        except Exception as err:
            _LOGGER.exception("Unexpected error restoring PC backup ZIP")
            return web.json_response({"error": str(err)}, status=500)

        return web.json_response(result, status=200)


def async_register_http_views(hass: HomeAssistant) -> None:
    """Register HTTP backup download/restore views on HA's web server."""
    if hasattr(hass, "http"):
        hass.http.register_view(ZigbeeBackupDownloadView())
        hass.http.register_view(ZigbeeBackupRestoreView())
