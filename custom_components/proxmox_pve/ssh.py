"""SSH-Zugriff auf den Proxmox-Host.

Wird nur für die Installation von Updates gebraucht, weil die Proxmox-API
dafür keine Funktion anbietet.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
from typing import Any

import asyncssh

from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import (
    CONF_KEY_FILE,
    CONF_KNOWN_HOSTS,
    CONF_SSH_USERNAME,
    DEFAULT_SSH_PORT,
    DEFAULT_SSH_USERNAME,
)

_LOGGER = logging.getLogger(__name__)


class PveSshError(Exception):
    """Allgemeiner Verbindungsfehler."""


class PveAuthError(PveSshError):
    """Anmeldung abgelehnt."""


class PveKeyError(PveSshError):
    """Schlüssel- oder known_hosts-Datei nicht lesbar."""


class PveSshClient:
    """Führt Befehle per SSH auf dem PVE-Host aus."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        username: str,
        password: str | None,
        key_file: str | None,
        known_hosts: str | None,
    ) -> None:
        self._hass = hass
        self._host = host
        self._port = port
        self._username = username
        self._password = password or None
        self._key_file = key_file or None
        self._known_hosts_file = known_hosts or None
        self._keys: list[asyncssh.SSHKey] | None = None
        self._known_hosts: Any = None
        self._loaded = False

    @classmethod
    def from_data(cls, hass: HomeAssistant, data: Mapping[str, Any]) -> PveSshClient:
        """Erzeugt den Client aus den Daten des Config-Entrys."""
        return cls(
            hass,
            data[CONF_HOST],
            DEFAULT_SSH_PORT,
            data.get(CONF_SSH_USERNAME, DEFAULT_SSH_USERNAME),
            None,
            data.get(CONF_KEY_FILE),
            data.get(CONF_KNOWN_HOSTS),
        )

    @property
    def sudo(self) -> str:
        """Präfix für Befehle, die root brauchen."""
        return "" if self._username == "root" else "sudo -n "

    async def _async_load_files(self) -> None:
        """Schlüssel und known_hosts außerhalb des Event-Loops laden."""
        if self._loaded:
            return
        if self._key_file:
            try:
                key = await self._hass.async_add_executor_job(
                    asyncssh.read_private_key, self._key_file
                )
            except (OSError, asyncssh.KeyImportError) as err:
                raise PveKeyError(f"Schlüssel {self._key_file}: {err}") from err
            self._keys = [key]
        if self._known_hosts_file:
            try:
                self._known_hosts = await self._hass.async_add_executor_job(
                    asyncssh.read_known_hosts, self._known_hosts_file
                )
            except (OSError, ValueError) as err:
                raise PveKeyError(
                    f"known_hosts {self._known_hosts_file}: {err}"
                ) from err
        self._loaded = True

    async def async_run(self, command: str, timeout: float = 60) -> tuple[int, str, str]:
        """Befehl ausführen, gibt (exit_code, stdout, stderr) zurück."""
        await self._async_load_files()
        kwargs: dict[str, Any] = {
            "host": self._host,
            "port": self._port,
            "username": self._username,
            # None = keine Host-Key-Prüfung, wenn keine known_hosts-Datei angegeben ist
            "known_hosts": self._known_hosts,
            "client_keys": self._keys,
            "agent_path": None,
            "connect_timeout": 15,
        }
        if self._password:
            kwargs["password"] = self._password

        try:
            async with asyncio.timeout(timeout):
                async with asyncssh.connect(**kwargs) as conn:
                    result = await conn.run(command, check=False)
        except asyncssh.PermissionDenied as err:
            raise PveAuthError(str(err)) from err
        except TimeoutError as err:
            raise PveSshError(f"Zeitüberschreitung nach {timeout} s") from err
        except (OSError, asyncssh.Error) as err:
            raise PveSshError(str(err)) from err

        return (
            result.exit_status if result.exit_status is not None else -1,
            str(result.stdout or ""),
            str(result.stderr or ""),
        )
