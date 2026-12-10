"""Datenabruf und Aktionen für einen Proxmox-VE-Node."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    ProxmoxApi,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxError,
    ProxmoxPermissionError,
)
from .backup import BackupJob, BackupSchedule, format_retention
from .disks import DiskInfo, apply_smart, map_storages, parse_disk_list
from .const import (
    BACKUP_JOB_COMMENT,
    BACKUP_JOB_ID,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DISK_SCAN_INTERVAL,
    DOMAIN,
    FAST_SCAN_INTERVAL,
    INSTALLED_KERNEL_RE,
    KERNEL_PACKAGE_RE,
    SSH_STATUS_SCRIPT,
    UPGRADE_COMMAND,
)
from .ssh import PveSshClient, PveSshError

_LOGGER = logging.getLogger(__name__)

type ProxmoxConfigEntry = ConfigEntry[ProxmoxCoordinator]


def version_key(value: str) -> tuple:
    """Natürliche Sortierung für Versionen wie 6.8.12-10-pve."""
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", value))


# --------------------------------------------------------------------------- #
# Datenmodell
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class PackageUpdate:
    name: str
    current: str
    new: str
    title: str = ""

    @property
    def is_kernel(self) -> bool:
        return bool(KERNEL_PACKAGE_RE.match(self.name))

    def as_text(self) -> str:
        return f"{self.name}: {self.current or 'neu'} → {self.new}"


@dataclass(slots=True)
class StorageInfo:
    name: str
    type: str
    content: list[str]
    total: int | None
    used: int | None
    avail: int | None
    active: bool
    enabled: bool
    shared: bool

    @property
    def usage_percent(self) -> float | None:
        if not self.total or self.used is None:
            return None
        return round(self.used / self.total * 100, 1)

    @property
    def supports_backup(self) -> bool:
        return "backup" in self.content


@dataclass(slots=True)
class TaskInfo:
    upid: str
    start: datetime | None
    end: datetime | None
    status: str | None

    @property
    def running(self) -> bool:
        return self.end is None and not self.status

    @property
    def result(self) -> str:
        if self.running:
            return "running"
        if self.status == "OK":
            return "success"
        if self.status and self.status.startswith("WARNINGS"):
            return "warning"
        return "failed"


@dataclass(slots=True)
class GuestInfo:
    vmid: int
    name: str
    type: str  # qemu | lxc
    status: str
    cpu: float | None
    maxcpu: int | None
    mem: int | None
    maxmem: int | None
    disk: int | None
    maxdisk: int | None
    uptime: int | None

    @property
    def is_container(self) -> bool:
        return self.type == "lxc"

    @property
    def label(self) -> str:
        return f"2. {'CT' if self.is_container else 'VM'} {self.vmid} {self.name}"

    @property
    def running(self) -> bool:
        return self.status == "running"

    @property
    def cpu_percent(self) -> float | None:
        if not self.running:
            return 0.0
        if self.cpu is None:
            return None
        return round(float(self.cpu) * 100, 1)

    @property
    def mem_percent(self) -> float | None:
        if not self.maxmem or self.mem is None:
            return None
        return round(self.mem / self.maxmem * 100, 1)

    @property
    def disk_used(self) -> int | None:
        # VMs melden ohne Gastagent keine Belegung (immer 0)
        if not self.is_container or self.disk is None:
            return None
        return self.disk

    @property
    def disk_percent(self) -> float | None:
        used = self.disk_used
        if used is None or not self.maxdisk:
            return None
        return round(used / self.maxdisk * 100, 1)


@dataclass(slots=True)
class ProxmoxData:
    node: str = ""
    pve_version: str = ""
    running_kernel: str = ""
    installed_kernels: list[str] = field(default_factory=list)
    updates: list[PackageUpdate] = field(default_factory=list)
    storages: dict[str, StorageInfo] = field(default_factory=dict)
    guests: dict[int, str] = field(default_factory=dict)
    guest_info: dict[int, GuestInfo] = field(default_factory=dict)
    disks: dict[str, DiskInfo] = field(default_factory=dict)
    storage_disks: dict[str, list[str]] = field(default_factory=dict)
    backup_jobs: list[BackupJob] = field(default_factory=list)
    managed_job: BackupJob | None = None
    last_backup: TaskInfo | None = None
    backup_files: list[dict[str, Any]] = field(default_factory=list)
    # nur mit SSH
    upgrade_running: bool | None = None
    last_upgrade: str = "unknown"

    @property
    def kernel_updates(self) -> list[PackageUpdate]:
        return [p for p in self.updates if p.is_kernel]

    @property
    def latest_kernel(self) -> str:
        return max(self.installed_kernels, key=version_key, default="")

    @property
    def reboot_required(self) -> bool:
        latest = self.latest_kernel
        return bool(
            latest
            and self.running_kernel
            and version_key(latest) > version_key(self.running_kernel)
        )

    @property
    def backup_running(self) -> bool:
        return bool(self.last_backup and self.last_backup.running)

    def disks_of_storage(self, name: str) -> list[DiskInfo]:
        return [self.disks[d] for d in self.storage_disks.get(name, []) if d in self.disks]

    @property
    def unassigned_disks(self) -> list[DiskInfo]:
        assigned = {d for devs in self.storage_disks.values() for d in devs}
        return [d for dev, d in self.disks.items() if dev not in assigned]

    @property
    def backup_storages(self) -> list[StorageInfo]:
        return [s for s in self.storages.values() if s.supports_backup and s.enabled]


def _ts(value: Any) -> datetime | None:
    try:
        return dt_util.utc_from_timestamp(int(value)) if value else None
    except (TypeError, ValueError):
        return None


def _bool(value: Any) -> bool:
    return str(value) in ("1", "True", "true")


# --------------------------------------------------------------------------- #
# Coordinator
# --------------------------------------------------------------------------- #


class ProxmoxCoordinator(DataUpdateCoordinator[ProxmoxData]):
    """Liest den Node regelmäßig aus. Installiert und startet nie selbstständig."""

    config_entry: ProxmoxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ProxmoxConfigEntry,
        api: ProxmoxApi,
        node: str,
        ssh: PveSshClient | None,
    ) -> None:
        self._normal_interval = timedelta(
            minutes=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{node}",
            update_interval=self._normal_interval,
        )
        self.api = api
        self.node = node
        self.ssh = ssh
        self._warned: set[str] = set()
        self._disk_cache: tuple[dict[str, DiskInfo], dict[str, list[str]]] | None = None
        self._disk_fetched: datetime | None = None

    @property
    def ssh_enabled(self) -> bool:
        return self.ssh is not None

    # ------------------------------------------------------------------ Abruf

    async def _optional(self, name: str, coro: Any, default: Any) -> Any:
        """Teilabfrage; fehlende Rechte führen nur zu einer Warnung."""
        try:
            return await coro
        except ProxmoxPermissionError as err:
            if name not in self._warned:
                self._warned.add(name)
                _LOGGER.warning(
                    "Keine Berechtigung für %s (%s) – Token-Rechte prüfen", name, err
                )
            return default
        except ProxmoxError as err:
            if isinstance(err, (ProxmoxAuthError, ProxmoxConnectionError)):
                raise
            _LOGGER.debug("Abfrage %s fehlgeschlagen: %s", name, err)
            return default

    async def _async_update_data(self) -> ProxmoxData:
        n = f"/nodes/{self.node}"
        try:
            status = await self.api.get(f"{n}/status")
            updates, versions, storages, jobs, guests, tasks = await asyncio.gather(
                self._optional("apt/update", self.api.get(f"{n}/apt/update"), []),
                self._optional("apt/versions", self.api.get(f"{n}/apt/versions"), []),
                self._optional("storage", self.api.get(f"{n}/storage"), []),
                self._optional("cluster/backup", self.api.get("/cluster/backup"), []),
                self._optional(
                    "cluster/resources",
                    self.api.get("/cluster/resources", type="vm"),
                    [],
                ),
                self._optional(
                    "tasks",
                    self.api.get(
                        f"{n}/tasks", typefilter="vzdump", limit=1, source="all"
                    ),
                    [],
                ),
            )
        except ProxmoxAuthError as err:
            raise ConfigEntryAuthFailed(f"API-Token abgelehnt: {err}") from err
        except ProxmoxError as err:
            raise UpdateFailed(f"Proxmox nicht erreichbar: {err}") from err

        data = ProxmoxData(node=self.node)
        status = status or {}

        pve = str(status.get("pveversion") or "")
        if pve.startswith("pve-manager/"):
            data.pve_version = pve.split("/")[1]
        kernel = status.get("current-kernel") or {}
        data.running_kernel = str(kernel.get("release") or "")
        if not data.running_kernel and status.get("kversion"):
            parts = str(status["kversion"]).split()
            data.running_kernel = parts[1] if len(parts) > 1 else ""

        for pkg in updates or []:
            data.updates.append(
                PackageUpdate(
                    name=str(pkg.get("Package")),
                    current=str(pkg.get("OldVersion") or ""),
                    new=str(pkg.get("Version") or ""),
                    title=str(pkg.get("Title") or ""),
                )
            )
        data.updates.sort(key=lambda p: p.name)

        for pkg in versions or []:
            match = INSTALLED_KERNEL_RE.match(str(pkg.get("Package") or ""))
            if match and pkg.get("CurrentState", "Installed") == "Installed":
                data.installed_kernels.append(match[1])

        for st in storages or []:
            info = StorageInfo(
                name=str(st.get("storage")),
                type=str(st.get("type") or ""),
                content=[c for c in str(st.get("content") or "").split(",") if c],
                total=st.get("total"),
                used=st.get("used"),
                avail=st.get("avail"),
                active=_bool(st.get("active", 0)),
                enabled=_bool(st.get("enabled", 1)),
                shared=_bool(st.get("shared", 0)),
            )
            data.storages[info.name] = info

        for res in guests or []:
            if res.get("vmid") is None:
                continue
            vmid = int(res["vmid"])
            name = str(res.get("name") or vmid)
            data.guests[vmid] = name
            if res.get("node") != self.node or _bool(res.get("template", 0)):
                continue
            data.guest_info[vmid] = GuestInfo(
                vmid=vmid,
                name=name,
                type=str(res.get("type") or "qemu"),
                status=str(res.get("status") or "unknown"),
                cpu=res.get("cpu"),
                maxcpu=res.get("maxcpu"),
                mem=res.get("mem"),
                maxmem=res.get("maxmem"),
                disk=res.get("disk"),
                maxdisk=res.get("maxdisk"),
                uptime=res.get("uptime"),
            )

        await self._async_update_disks(data)

        data.backup_jobs = [BackupJob.from_api(j) for j in jobs or []]
        data.managed_job = next(
            (
                j
                for j in data.backup_jobs
                if j.id == BACKUP_JOB_ID or j.comment == BACKUP_JOB_COMMENT
            ),
            None,
        )

        if tasks:
            t = tasks[0]
            data.last_backup = TaskInfo(
                upid=str(t.get("upid")),
                start=_ts(t.get("starttime")),
                end=_ts(t.get("endtime")),
                status=t.get("status"),
            )

        job = data.managed_job
        if job and job.storage and job.storage in data.storages:
            files = await self._optional(
                "storage content",
                self.api.get(f"{n}/storage/{job.storage}/content", content="backup"),
                [],
            )
            data.backup_files = sorted(
                files or [], key=lambda f: f.get("ctime", 0), reverse=True
            )

        if self.ssh is not None:
            await self._async_update_ssh(data)

        busy = data.backup_running or bool(data.upgrade_running)
        self.update_interval = (
            timedelta(seconds=FAST_SCAN_INTERVAL) if busy else self._normal_interval
        )
        return data

    async def _async_update_disks(self, data: ProxmoxData) -> None:
        """Datenträger + SMART, nur alle DISK_SCAN_INTERVAL (smartctl weckt Platten)."""
        now = dt_util.utcnow()
        if (
            self._disk_cache is not None
            and self._disk_fetched is not None
            and now - self._disk_fetched < DISK_SCAN_INTERVAL
        ):
            data.disks, data.storage_disks = self._disk_cache
            return

        n = f"/nodes/{self.node}/disks"
        disk_list, cfg_list, lvm, zfs_list, directories = await asyncio.gather(
            self._optional("disks/list", self.api.get(f"{n}/list"), []),
            self._optional("storage config", self.api.get("/storage"), []),
            self._optional("disks/lvm", self.api.get(f"{n}/lvm"), {}),
            self._optional("disks/zfs", self.api.get(f"{n}/zfs"), []),
            self._optional("disks/directory", self.api.get(f"{n}/directory"), []),
        )
        disks = parse_disk_list(disk_list or [])

        async def _smart(dev: str) -> None:
            smart = await self._optional(
                "disks/smart", self.api.get(f"{n}/smart", disk=dev), None
            )
            apply_smart(disks[dev], smart)

        pools = [str(p.get("name")) for p in zfs_list or [] if p.get("name")]
        zfs_details = await asyncio.gather(
            *(self._optional("disks/zfs", self.api.get(f"{n}/zfs/{p}"), {}) for p in pools),
            *(_smart(dev) for dev in disks),
        )
        zfs = dict(zip(pools, zfs_details[: len(pools)]))

        storage_cfg = {
            str(c.get("storage")): c
            for c in cfg_list or []
            if str(c.get("storage")) in data.storages
        }
        mapping = map_storages(storage_cfg, disks, lvm, zfs, directories or [])

        self._disk_cache = (disks, mapping)
        self._disk_fetched = now
        data.disks, data.storage_disks = disks, mapping

    async def _async_update_ssh(self, data: ProxmoxData) -> None:
        try:
            _, out, _ = await self.ssh.async_run(SSH_STATUS_SCRIPT, timeout=30)
        except PveSshError as err:
            _LOGGER.debug("SSH-Status nicht abrufbar: %s", err)
            return
        section = None
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("###"):
                section = line[3:]
            elif section == "RUNNING" and line:
                data.upgrade_running = line in ("active", "activating", "reloading")
            elif section == "LASTRESULT" and line.startswith("EXIT="):
                data.last_upgrade = "success" if line == "EXIT=0" else "failed"
        if data.upgrade_running is None:
            data.upgrade_running = False

    # ---------------------------------------------------------------- Aktionen

    async def _call(self, coro: Any) -> Any:
        try:
            return await coro
        except ProxmoxPermissionError as err:
            raise HomeAssistantError(f"Keine Berechtigung: {err}") from err
        except ProxmoxError as err:
            raise HomeAssistantError(f"Proxmox-Fehler: {err}") from err

    async def _wait_task(self, upid: str, timeout: int = 180) -> None:
        """Auf einen PVE-Task warten (z.B. apt update)."""
        path = f"/nodes/{self.node}/tasks/{upid}/status"
        for _ in range(timeout // 3):
            status = await self._call(self.api.get(path)) or {}
            if status.get("status") == "stopped":
                if status.get("exitstatus") not in (None, "OK"):
                    raise HomeAssistantError(f"Task fehlgeschlagen: {status['exitstatus']}")
                return
            await asyncio.sleep(3)

    async def async_refresh_updates(self) -> None:
        """Paketlisten auf dem Host aktualisieren (apt update)."""
        upid = await self._call(self.api.post(f"/nodes/{self.node}/apt/update"))
        if upid:
            await self._wait_task(str(upid))
        await self.async_request_refresh()

    async def async_install_updates(self) -> None:
        """Updates per SSH im Hintergrund installieren (nur auf Knopfdruck)."""
        if self.ssh is None:
            raise HomeAssistantError(
                "Für die Installation ist SSH nötig (Integration → Konfigurieren → SSH)"
            )
        await self.async_refresh()
        data = self.data
        if data is None:
            raise HomeAssistantError("Kein Status vom Proxmox-Host vorhanden")
        if data.upgrade_running:
            raise HomeAssistantError("Auf dem Host läuft bereits ein Update")
        if data.backup_running:
            raise HomeAssistantError("Auf dem Host läuft gerade ein Backup")
        if not data.updates:
            raise HomeAssistantError("Keine Updates verfügbar")
        try:
            code, out, err = await self.ssh.async_run(self.ssh.sudo + UPGRADE_COMMAND)
        except PveSshError as e:
            raise HomeAssistantError(f"SSH-Fehler: {e}") from e
        if code != 0:
            raise HomeAssistantError(f"Start fehlgeschlagen (Exit {code}): {(err or out).strip()}")
        await self.async_refresh()

    async def async_reboot(self) -> None:
        """Host neu starten (nur auf Knopfdruck)."""
        data = self.data
        if data and data.upgrade_running:
            raise HomeAssistantError("Neustart abgelehnt: es läuft gerade ein Update")
        if data and data.backup_running:
            raise HomeAssistantError("Neustart abgelehnt: es läuft gerade ein Backup")
        await self._call(self.api.post(f"/nodes/{self.node}/status", command="reboot"))

    # ----------------------------------------------------------------- Backup

    def _job_params(self, job: BackupJob) -> dict[str, Any]:
        params: dict[str, Any] = {
            "storage": job.storage,
            "mode": job.mode,
            "compress": "zstd",
            "notes-template": "{{guestname}}",
        }
        if job.retention:
            params["prune-backups"] = format_retention(job.retention)
        if job.all_guests:
            params["all"] = 1
        else:
            params["vmid"] = ",".join(str(v) for v in job.vmids)
        return params

    async def async_backup_now(self) -> None:
        job = self.data.managed_job if self.data else None
        if job is None:
            raise HomeAssistantError(
                "Noch kein Backup eingerichtet (Integration → Konfigurieren → Backup)"
            )
        if self.data.backup_running:
            raise HomeAssistantError("Es läuft bereits ein Backup")
        await self._call(
            self.api.post(f"/nodes/{self.node}/vzdump", **self._job_params(job))
        )
        await self.async_request_refresh()

    async def async_set_backup_enabled(self, enabled: bool) -> None:
        job = self.data.managed_job if self.data else None
        if job is None:
            raise HomeAssistantError("Noch kein Backup eingerichtet")
        await self._call(self.api.put(f"/cluster/backup/{job.id}", enabled=enabled))
        await self.async_request_refresh()

    async def async_save_backup_job(
        self,
        *,
        job: BackupJob | None,
        storage: str,
        schedule: BackupSchedule,
        vmids: list[int],
        mode: str,
        retention: dict[str, int],
        enabled: bool,
    ) -> None:
        """Backup-Job anlegen (job=None) oder ändern. Wirft ProxmoxError bei Fehlern.

        Aufbewahrung: alle Werte 0 = Einstellung des Speichers verwenden.
        """
        params: dict[str, Any] = {
            "schedule": schedule.to_calendar_event(),
            "storage": storage,
            "mode": mode,
            "enabled": enabled,
        }
        use_retention = any(int(v or 0) > 0 for v in retention.values())
        delete: list[str] = []
        if use_retention:
            params["prune-backups"] = format_retention(retention)
        elif job is not None and job.raw.get("prune-backups"):
            delete.append("prune-backups")

        if job is not None:
            if vmids:
                params["all"] = 0
                params["vmid"] = ",".join(str(v) for v in vmids)
            else:
                params["all"] = 1
                if job.vmids:
                    delete.append("vmid")
            if delete:
                params["delete"] = ",".join(delete)
            await self.api.put(f"/cluster/backup/{job.id}", **params)
            await self.async_refresh()
            return

        # Neuer Job
        params.update(
            {"compress": "zstd", "node": self.node, "notes-template": "{{guestname}}"}
        )
        if vmids:
            params["vmid"] = ",".join(str(v) for v in vmids)
        else:
            params["all"] = 1
        if self.data is None or self.data.managed_job is None:
            # Erster Job wird der von HA verwaltete (Schalter / „Backup jetzt“)
            params["comment"] = BACKUP_JOB_COMMENT
            try:
                await self.api.post("/cluster/backup", id=BACKUP_JOB_ID, **params)
            except ProxmoxError as err:
                if "id" not in str(err):
                    raise
                await self.api.post("/cluster/backup", **params)
        else:
            params["comment"] = "Angelegt über Home Assistant"
            await self.api.post("/cluster/backup", **params)
        await self.async_refresh()

    async def async_delete_backup_job(self, job: BackupJob) -> None:
        await self.api.delete(f"/cluster/backup/{job.id}")
        await self.async_refresh()
