"""Schlanker Client für die Proxmox-VE-REST-API (Authentifizierung per API-Token)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import aiohttp


class ProxmoxError(Exception):
    """Allgemeiner Fehler."""


class ProxmoxConnectionError(ProxmoxError):
    """Host nicht erreichbar."""


class ProxmoxAuthError(ProxmoxError):
    """Token ungültig."""


class ProxmoxPermissionError(ProxmoxError):
    """Token hat nicht die nötigen Rechte."""


class ProxmoxTfaRequired(ProxmoxError):
    """Anmeldung verlangt einen zweiten Faktor."""


class ProxmoxApi:
    """Zugriff auf https://<host>:8006/api2/json."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
        token_id: str,
        token_secret: str,
    ) -> None:
        self._session = session
        self.web_url = f"https://{host}:{port}"
        self._base = f"{self.web_url}/api2/json"
        self._headers = {
            "Authorization": f"PVEAPIToken={token_id.strip()}={token_secret.strip()}"
        }

    @classmethod
    async def login(
        cls,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
        username: str,
        password: str,
    ) -> ProxmoxApi:
        """Mit Benutzer/Passwort anmelden (nur für die einmalige Einrichtung)."""
        api = cls(session, host, port, "", "")
        api._headers = {}
        try:
            data = await api._request(
                "POST", "/access/ticket", data={"username": username, "password": password}
            )
        except ProxmoxPermissionError as err:
            raise ProxmoxAuthError(str(err)) from err
        if not data or "ticket" not in data:
            raise ProxmoxAuthError("Kein Ticket erhalten")
        if data.get("NeedTFA") or str(data.get("ticket", "")).startswith("PVE:!tfa!"):
            raise ProxmoxTfaRequired("Zwei-Faktor-Anmeldung ist aktiv")
        api._headers = {
            "Cookie": f"PVEAuthCookie={data['ticket']}",
            "CSRFPreventionToken": str(data.get("CSRFPreventionToken", "")),
        }
        return api

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        if data is not None:
            data = {k: _form_value(v) for k, v in data.items() if v is not None}
        try:
            async with asyncio.timeout(30):
                async with self._session.request(
                    method,
                    self._base + path,
                    headers=self._headers,
                    params=params,
                    data=data,
                ) as resp:
                    text = await resp.text()
                    reason = getattr(resp, "reason", None) or ""
                    if resp.status == 401:
                        raise ProxmoxAuthError(reason or "401")
                    if resp.status == 403:
                        raise ProxmoxPermissionError(reason or "403")
                    if resp.status >= 400:
                        raise ProxmoxError(
                            f"{resp.status} {reason}: {_error_details(text)}"
                        )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ProxmoxConnectionError(str(err) or type(err).__name__) from err
        try:
            return json.loads(text).get("data")
        except ValueError as err:
            raise ProxmoxError(f"Ungültige Antwort: {text[:200]}") from err

    async def get(self, path: str, /, **params: Any) -> Any:
        return await self._request("GET", path, params=params or None)

    async def post(self, path: str, /, **data: Any) -> Any:
        return await self._request("POST", path, data=data)

    async def put(self, path: str, /, **data: Any) -> Any:
        return await self._request("PUT", path, data=data)

    async def delete(self, path: str) -> Any:
        return await self._request("DELETE", path)

    # --- Komfortfunktionen ---------------------------------------------------

    async def nodes(self) -> list[dict[str, Any]]:
        return await self.get("/nodes") or []

    async def version(self) -> dict[str, Any]:
        return await self.get("/version") or {}


def _form_value(value: Any) -> Any:
    if isinstance(value, bool):
        return 1 if value else 0
    return value


def _error_details(text: str) -> str:
    try:
        body = json.loads(text)
    except ValueError:
        return text[:200]
    errors = body.get("errors")
    if isinstance(errors, dict):
        return "; ".join(f"{k}: {v}" for k, v in errors.items())
    return str(body.get("message") or text[:200])
