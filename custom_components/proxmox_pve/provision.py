"""Einmalige automatische Einrichtung mit dem root-Passwort.

Legt auf dem Proxmox-Host Rolle, Benutzer und API-Token an und hinterlegt einen
neu erzeugten SSH-Schlüssel. Das Passwort wird nur während der Einrichtung
verwendet und nicht gespeichert.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
from typing import Any

import asyncssh

from homeassistant.core import HomeAssistant

from .api import ProxmoxApi, ProxmoxError

_LOGGER = logging.getLogger(__name__)

ROLE_ID = "HomeAssistant"
USER_ID = "homeassistant@pve"
ROLE_PRIVS = (
    "Sys.Audit Sys.Modify Sys.PowerMgmt Datastore.Audit Datastore.Allocate "
    "Datastore.AllocateSpace VM.Audit VM.Backup"
)


class ProvisionError(Exception):
    """Einrichtung auf dem Host fehlgeschlagen."""


class SshSetupError(ProvisionError):
    """SSH-Schlüssel konnte nicht hinterlegt werden."""


def _exists(err: ProxmoxError) -> bool:
    return "already exists" in str(err).lower()


async def async_create_api_token(api: ProxmoxApi) -> tuple[str, str]:
    """Rolle, Benutzer, Rechte und Token anlegen. Gibt (token_id, secret) zurück."""
    try:
        try:
            await api.post("/access/roles", roleid=ROLE_ID, privs=ROLE_PRIVS)
        except ProxmoxError as err:
            if not _exists(err):
                raise
            await api.put(f"/access/roles/{ROLE_ID}", privs=ROLE_PRIVS)

        try:
            await api.post(
                "/access/users", userid=USER_ID, comment="Home Assistant (PVE Manager)"
            )
        except ProxmoxError as err:
            if not _exists(err):
                raise

        await api.put("/access/acl", path="/", roles=ROLE_ID, users=USER_ID, propagate=1)

        # Eigener Tokenname je Einrichtung, damit kein bestehender Token ersetzt wird
        token_name = f"ha-{secrets.token_hex(3)}"
        result = await api.post(
            f"/access/users/{USER_ID}/token/{token_name}",
            privsep=0,
            comment="Home Assistant (PVE Manager)",
        )
    except ProxmoxError as err:
        raise ProvisionError(str(err)) from err

    secret = (result or {}).get("value")
    token_id = (result or {}).get("full-tokenid") or f"{USER_ID}!{token_name}"
    if not secret:
        raise ProvisionError("Proxmox hat kein Token-Secret zurückgegeben")
    return token_id, secret


def _key_paths(hass: HomeAssistant, host: str) -> tuple[str, str]:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", host)
    ssh_dir = hass.config.path(".ssh")
    return (
        os.path.join(ssh_dir, f"proxmox_pve_{safe}"),
        os.path.join(ssh_dir, f"proxmox_pve_{safe}_known_hosts"),
    )


def _write_key(key_file: str) -> str:
    """Neuen ed25519-Schlüssel schreiben (falls noch keiner da ist), Public Key zurückgeben."""
    os.makedirs(os.path.dirname(key_file), mode=0o700, exist_ok=True)
    if os.path.exists(key_file):
        key = asyncssh.read_private_key(key_file)
    else:
        key = asyncssh.generate_private_key("ssh-ed25519", comment="homeassistant-proxmox-pve")
        key.write_private_key(key_file)
        os.chmod(key_file, 0o600)
    return key.export_public_key().decode().strip()


def _write_known_hosts(path: str, host: str, host_key: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"{host} {host_key}\n")
    os.chmod(path, 0o600)


async def async_setup_ssh_key(
    hass: HomeAssistant, host: str, password: str, username: str = "root"
) -> dict[str, Any]:
    """Schlüssel erzeugen und per Passwort-Login auf dem Host eintragen.

    Gibt die Werte für den Config-Entry zurück (key_file, known_hosts).
    """
    key_file, known_hosts = _key_paths(hass, host)
    try:
        public_key = await hass.async_add_executor_job(_write_key, key_file)
    except (OSError, asyncssh.Error) as err:
        raise SshSetupError(f"Schlüssel konnte nicht erzeugt werden: {err}") from err

    quoted = public_key.replace("'", "")
    command = (
        "umask 077; mkdir -p ~/.ssh; touch ~/.ssh/authorized_keys; "
        f"grep -qxF '{quoted}' ~/.ssh/authorized_keys || "
        f"echo '{quoted}' >> ~/.ssh/authorized_keys"
    )
    try:
        async with asyncio.timeout(30):
            async with asyncssh.connect(
                host,
                port=22,
                username=username,
                password=password,
                known_hosts=None,
                client_keys=None,
                agent_path=None,
                connect_timeout=15,
            ) as conn:
                server_key = conn.get_server_host_key()
                result = await conn.run(command, check=False)
    except asyncssh.PermissionDenied as err:
        raise SshSetupError(
            "SSH-Anmeldung als root abgelehnt (Passwort falsch oder Passwort-Login per SSH gesperrt)"
        ) from err
    except (OSError, asyncssh.Error, TimeoutError) as err:
        raise SshSetupError(f"SSH nicht erreichbar: {err}") from err

    if result.exit_status != 0:
        raise SshSetupError(f"Schlüssel konnte nicht eingetragen werden: {result.stderr}")

    if server_key is not None:
        await hass.async_add_executor_job(
            _write_known_hosts,
            known_hosts,
            host,
            server_key.export_public_key().decode().strip(),
        )
    else:
        known_hosts = ""

    return {"key_file": key_file, "known_hosts": known_hosts}
