"""Einrichtung und Optionen über die Oberfläche."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import time
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_VERIFY_SSL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from . import create_api
from .api import (
    ProxmoxApi,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxError,
    ProxmoxPermissionError,
    ProxmoxTfaRequired,
)
from .backup import BackupSchedule
from .const import (
    BACKUP_MODES,
    CONF_KEY_FILE,
    CONF_KNOWN_HOSTS,
    CONF_NODE,
    CONF_SCAN_INTERVAL,
    CONF_SSH_ENABLED,
    CONF_SSH_USERNAME,
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    DEFAULT_KEY_FILE,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SSH_USERNAME,
    DOMAIN,
    RETENTION_KEYS,
    WEEKDAYS,
)
from .provision import (
    ProvisionError,
    SshSetupError,
    async_create_api_token,
    async_setup_ssh_key,
)
from .ssh import PveAuthError, PveKeyError, PveSshClient, PveSshError

_LOGGER = logging.getLogger(__name__)

SSH_CHECK = "command -v apt-get >/dev/null && command -v systemd-run >/dev/null && echo OK"
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


async def _validate_api(hass, data: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    """Gibt (Nodes, Fehler) zurück."""
    errors: dict[str, str] = {}
    nodes: list[str] = []
    try:
        api = create_api(hass, data)
        nodes = sorted(str(n["node"]) for n in await api.nodes())
        if not nodes:
            errors["base"] = "no_nodes"
        else:
            await api.get(f"/nodes/{nodes[0]}/status")
    except ProxmoxAuthError:
        errors["base"] = "invalid_auth"
    except ProxmoxPermissionError:
        errors["base"] = "missing_permissions"
    except ProxmoxConnectionError:
        errors["base"] = "cannot_connect"
    except ProxmoxError:
        _LOGGER.exception("Proxmox-Fehler bei der Einrichtung")
        errors["base"] = "unknown"
    return nodes, errors


async def _validate_ssh(hass, data: dict[str, Any]) -> dict[str, str]:
    client = PveSshClient.from_data(hass, data)
    try:
        code, out, _ = await client.async_run(client.sudo + "true && " + SSH_CHECK, timeout=30)
    except PveAuthError:
        return {"base": "ssh_invalid_auth"}
    except PveKeyError:
        return {"base": "ssh_key_file"}
    except PveSshError:
        return {"base": "ssh_cannot_connect"}
    if code != 0 or "OK" not in out:
        return {"base": "ssh_not_pve"}
    return {}


async def _apply_ssh_input(
    hass, data: dict[str, Any], user_input: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str], str]:
    """SSH-Eingaben übernehmen. Mit root-Passwort wird der Schlüssel automatisch eingerichtet.

    Gibt (neue Daten, Fehler, Fehlertext) zurück. Das Passwort landet nie in den Daten.
    """
    user_input = dict(user_input)
    password = user_input.pop(CONF_PASSWORD, None)
    data = {**data, **user_input}
    if not data.get(CONF_SSH_ENABLED):
        return data, {}, ""
    if password:
        try:
            data.update(
                await async_setup_ssh_key(
                    hass, data[CONF_HOST], password, data.get(CONF_SSH_USERNAME) or "root"
                )
            )
        except SshSetupError as err:
            return data, {"base": "ssh_setup_failed"}, f"\n\n**Fehler:** {err}"
    errors = await _validate_ssh(hass, data)
    return data, errors, ""


def _ssh_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_SSH_ENABLED, default=defaults.get(CONF_SSH_ENABLED, False)
            ): BooleanSelector(),
            vol.Optional(
                CONF_SSH_USERNAME,
                default=defaults.get(CONF_SSH_USERNAME, DEFAULT_SSH_USERNAME),
            ): str,
            vol.Optional(CONF_PASSWORD): PASSWORD,
            vol.Optional(
                CONF_KEY_FILE, default=defaults.get(CONF_KEY_FILE, DEFAULT_KEY_FILE)
            ): str,
            vol.Optional(
                CONF_KNOWN_HOSTS, default=defaults.get(CONF_KNOWN_HOSTS, "")
            ): str,
        }
    )


class ProxmoxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Einrichtung: automatisch mit root-Passwort oder manuell mit API-Token."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._nodes: list[str] = []
        # nur für die automatische Einrichtung, wird nie gespeichert
        self._auto = False
        self._password: str | None = None
        self._login_api: ProxmoxApi | None = None
        self._token: tuple[str, str] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["auto", "token"])

    # ------------------------------------------------- automatisch (root-Passwort)

    def _auto_form(
        self, defaults: Mapping[str, Any], errors: dict[str, str], error_text: str = ""
    ) -> ConfigFlowResult:
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
                vol.Required(
                    CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
                vol.Required(CONF_PASSWORD): PASSWORD,
                vol.Required(
                    CONF_SSH_ENABLED, default=defaults.get(CONF_SSH_ENABLED, True)
                ): BooleanSelector(),
                vol.Required(
                    CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, False)
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="auto",
            data_schema=schema,
            errors=errors,
            description_placeholders={"error": error_text},
        )

    async def async_step_auto(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self._auto_form({}, {})

        errors: dict[str, str] = {}
        data = {
            CONF_HOST: user_input[CONF_HOST].strip(),
            CONF_PORT: int(user_input[CONF_PORT]),
            CONF_VERIFY_SSL: user_input[CONF_VERIFY_SSL],
            CONF_SSH_ENABLED: user_input[CONF_SSH_ENABLED],
        }
        session = async_get_clientsession(self.hass, verify_ssl=data[CONF_VERIFY_SSL])
        try:
            api = await ProxmoxApi.login(
                session, data[CONF_HOST], data[CONF_PORT], "root@pam", user_input[CONF_PASSWORD]
            )
            nodes = sorted(str(n["node"]) for n in await api.nodes())
        except ProxmoxTfaRequired:
            errors["base"] = "tfa_required"
        except ProxmoxAuthError:
            errors["base"] = "invalid_password"
        except ProxmoxConnectionError:
            errors["base"] = "cannot_connect"
        except ProxmoxError:
            _LOGGER.exception("Anmeldung an Proxmox fehlgeschlagen")
            errors["base"] = "unknown"
        else:
            if not nodes:
                errors["base"] = "no_nodes"
        if errors:
            return self._auto_form(user_input, errors)

        self._auto = True
        self._data = data
        self._nodes = nodes
        self._password = user_input[CONF_PASSWORD]
        self._login_api = api
        if len(nodes) == 1:
            return await self._async_select_node(nodes[0])
        return await self.async_step_node()

    async def _async_finish_auto(self) -> ConfigFlowResult:
        assert self._login_api is not None and self._password is not None
        defaults = {**self._data}
        try:
            if self._token is None:
                self._token = await async_create_api_token(self._login_api)
            data = {
                **self._data,
                CONF_TOKEN_ID: self._token[0],
                CONF_TOKEN_SECRET: self._token[1],
            }
            if data[CONF_SSH_ENABLED]:
                ssh = await async_setup_ssh_key(self.hass, data[CONF_HOST], self._password)
                data.update(ssh)
                data[CONF_SSH_USERNAME] = "root"
        except SshSetupError as err:
            return self._auto_form(
                defaults, {"base": "ssh_setup_failed"}, f"\n\n**Fehler:** {err}"
            )
        except ProvisionError as err:
            return self._auto_form(
                defaults, {"base": "provision_failed"}, f"\n\n**Fehler:** {err}"
            )

        # Token prüfen, bevor wir speichern
        _, errors = await _validate_api(self.hass, data)
        if errors:
            return self._auto_form(defaults, errors)

        self._password = None
        return self.async_create_entry(title=f"Proxmox {data[CONF_NODE]}", data=data)

    # ------------------------------------------------------ manuell (API-Token)

    async def async_step_token(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**user_input, CONF_PORT: int(user_input[CONF_PORT])}
            nodes, errors = await _validate_api(self.hass, data)
            if not errors:
                self._auto = False
                self._data = data
                self._nodes = nodes
                if len(nodes) == 1:
                    return await self._async_select_node(nodes[0])
                return await self.async_step_node()

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
                vol.Required(
                    CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
                vol.Required(
                    CONF_TOKEN_ID, default=defaults.get(CONF_TOKEN_ID, "")
                ): str,
                vol.Required(CONF_TOKEN_SECRET): PASSWORD,
                vol.Required(
                    CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, False)
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="token", data_schema=schema, errors=errors)

    async def async_step_node(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return await self._async_select_node(user_input[CONF_NODE])
        return self.async_show_form(
            step_id="node",
            data_schema=vol.Schema(
                {vol.Required(CONF_NODE): SelectSelector(SelectSelectorConfig(options=self._nodes))}
            ),
        )

    async def _async_select_node(self, node: str) -> ConfigFlowResult:
        self._data[CONF_NODE] = node
        await self.async_set_unique_id(f"{self._data[CONF_HOST]}_{node}")
        self._abort_if_unique_id_configured()
        if self._auto:
            return await self._async_finish_auto()
        return await self.async_step_ssh()

    async def async_step_ssh(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            data, errors, placeholders["error"] = await _apply_ssh_input(
                self.hass, {**self._data}, user_input
            )
            if not errors:
                return self.async_create_entry(
                    title=f"Proxmox {self._data[CONF_NODE]}", data=data
                )
        return self.async_show_form(
            step_id="ssh",
            data_schema=_ssh_schema(user_input or {}),
            errors=errors,
            description_placeholders=placeholders,
        )

    # ---------------------------------------------------------------- Reauth

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            data = {**entry.data, **user_input}
            _, errors = await _validate_api(self.hass, data)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_TOKEN_ID, default=entry.data.get(CONF_TOKEN_ID, "")
                    ): str,
                    vol.Required(CONF_TOKEN_SECRET): PASSWORD,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ProxmoxOptionsFlow()


# --------------------------------------------------------------------------- #
# Optionen: Backup / SSH / Allgemein
# --------------------------------------------------------------------------- #

FIELD_STORAGE = "storage"
FIELD_WEEKDAYS = "weekdays"
FIELD_TIME = "time"
FIELD_GUESTS = "guests"
FIELD_MODE = "mode"
FIELD_ENABLED = "enabled"


def _retention_field(key: str) -> str:
    return key.replace("-", "_")


class ProxmoxOptionsFlow(OptionsFlow):
    """Menü unter „Konfigurieren“."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["backup", "ssh", "general"])

    # ---------------------------------------------------------------- Backup

    async def async_step_backup(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        coordinator = getattr(self.config_entry, "runtime_data", None)
        if coordinator is None or coordinator.data is None:
            return self.async_abort(reason="not_loaded")
        data = coordinator.data
        storages = data.backup_storages
        if not storages:
            return self.async_abort(reason="no_backup_storage")

        errors: dict[str, str] = {}
        placeholders = {"error": ""}

        if user_input is not None:
            weekdays = user_input.get(FIELD_WEEKDAYS) or []
            if not weekdays:
                errors[FIELD_WEEKDAYS] = "no_weekday"
            else:
                hh, mm, *_ = (int(x) for x in user_input[FIELD_TIME].split(":"))
                try:
                    await coordinator.async_save_backup_job(
                        storage=user_input[FIELD_STORAGE],
                        schedule=BackupSchedule(weekdays, time(hh, mm)),
                        vmids=[int(v) for v in user_input.get(FIELD_GUESTS) or []],
                        mode=user_input[FIELD_MODE],
                        retention={
                            k: int(user_input.get(_retention_field(k)) or 0)
                            for k in RETENTION_KEYS
                        },
                        enabled=user_input[FIELD_ENABLED],
                    )
                except ProxmoxError as err:
                    errors["base"] = "api_error"
                    placeholders["error"] = f"\n\n**Fehler:** {err}"
                else:
                    return self.async_create_entry(data=dict(self.config_entry.options))

        # Vorbelegung: aktueller Job aus PVE oder sinnvolle Standardwerte
        job = data.managed_job
        if user_input is not None:
            defaults = user_input
        elif job is not None:
            defaults = {
                FIELD_STORAGE: job.storage,
                FIELD_WEEKDAYS: job.schedule.weekdays if job.schedule else list(WEEKDAYS),
                FIELD_TIME: job.schedule.at.strftime("%H:%M:00") if job.schedule else "02:00:00",
                FIELD_GUESTS: [] if job.all_guests else [str(v) for v in job.vmids],
                FIELD_MODE: job.mode if job.mode in BACKUP_MODES else "snapshot",
                FIELD_ENABLED: job.enabled,
                **{_retention_field(k): job.retention.get(k, 0) for k in RETENTION_KEYS},
            }
        else:
            preferred = next((s for s in storages if s.name != "local"), storages[0])
            defaults = {
                FIELD_STORAGE: preferred.name,
                FIELD_WEEKDAYS: list(WEEKDAYS),
                FIELD_TIME: "02:00:00",
                FIELD_GUESTS: [],
                FIELD_MODE: "snapshot",
                FIELD_ENABLED: True,
                "keep_last": 0,
                "keep_daily": 7,
                "keep_weekly": 4,
                "keep_monthly": 3,
                "keep_yearly": 0,
            }

        storage_options = [
            SelectOptionDict(
                value=s.name,
                label=(
                    f"{s.name} ({s.type}, {s.avail / 1024**3:.0f} GiB frei)"
                    if s.avail is not None
                    else f"{s.name} ({s.type}, nicht aktiv)"
                ),
            )
            for s in storages
        ]
        guest_options = [
            SelectOptionDict(value=str(vmid), label=f"{vmid} – {name}")
            for vmid, name in sorted(data.guests.items())
        ]
        number = NumberSelector(
            NumberSelectorConfig(min=0, max=999, step=1, mode=NumberSelectorMode.BOX)
        )

        schema_dict: dict[Any, Any] = {
            vol.Required(FIELD_ENABLED, default=defaults.get(FIELD_ENABLED, True)): BooleanSelector(),
            vol.Required(FIELD_STORAGE, default=defaults.get(FIELD_STORAGE)): SelectSelector(
                SelectSelectorConfig(options=storage_options, mode=SelectSelectorMode.DROPDOWN)
            ),
            vol.Required(FIELD_WEEKDAYS, default=defaults.get(FIELD_WEEKDAYS)): SelectSelector(
                SelectSelectorConfig(
                    options=WEEKDAYS,
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                    translation_key="weekday",
                )
            ),
            vol.Required(FIELD_TIME, default=defaults.get(FIELD_TIME, "02:00:00")): TimeSelector(),
            vol.Optional(FIELD_GUESTS, default=defaults.get(FIELD_GUESTS, [])): SelectSelector(
                SelectSelectorConfig(
                    options=guest_options, multiple=True, mode=SelectSelectorMode.DROPDOWN
                )
            ),
            vol.Required(FIELD_MODE, default=defaults.get(FIELD_MODE, "snapshot")): SelectSelector(
                SelectSelectorConfig(
                    options=BACKUP_MODES,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="backup_mode",
                )
            ),
        }
        for key in RETENTION_KEYS:
            field = _retention_field(key)
            schema_dict[vol.Required(field, default=defaults.get(field, 0))] = number

        return self.async_show_form(
            step_id="backup",
            data_schema=vol.Schema(schema_dict),
            errors=errors,
            description_placeholders=placeholders,
        )

    # ------------------------------------------------------------------- SSH

    async def async_step_ssh(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            new_data, errors, placeholders["error"] = await _apply_ssh_input(
                self.hass, dict(self.config_entry.data), user_input
            )
            if not errors:
                self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)
                return self.async_create_entry(data=dict(self.config_entry.options))
        return self.async_show_form(
            step_id="ssh",
            data_schema=_ssh_schema(user_input or self.config_entry.data),
            errors=errors,
            description_placeholders=placeholders,
        )

    # -------------------------------------------------------------- Allgemein

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **self.config_entry.options,
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                }
            )
        current = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        return self.async_show_form(
            step_id="general",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCAN_INTERVAL, default=current): NumberSelector(
                        NumberSelectorConfig(
                            min=1, max=1440, step=1, unit_of_measurement="min",
                            mode=NumberSelectorMode.BOX,
                        )
                    )
                }
            ),
        )
