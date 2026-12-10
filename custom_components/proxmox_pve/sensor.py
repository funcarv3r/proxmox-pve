"""Sensoren: Updates, Kernel, Backup, Storages, VMs/CTs, Datenträger."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfInformation,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .backup import WEEKDAY_SHORT_DE, describe_retention
from .const import UPGRADE_LOG
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator, ProxmoxData
from .coordinator import GuestInfo
from .disks import NETWORK_STORAGE_TYPES, DiskInfo
from .entity import (
    ProxmoxDiskEntity,
    ProxmoxEntity,
    ProxmoxGuestEntity,
    ProxmoxStorageEntity,
)

MAX_LISTED = 100


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        UpdatesSensor(coordinator, "updates_available"),
        KernelUpdatesSensor(coordinator, "kernel_updates"),
        RunningKernelSensor(coordinator, "running_kernel"),
        BackupScheduleSensor(coordinator, "backup_schedule"),
        BackupNextRunSensor(coordinator, "backup_next_run"),
        BackupLastRunSensor(coordinator, "backup_last_run"),
        BackupLastResultSensor(coordinator, "backup_last_result"),
        BackupCountSensor(coordinator, "backup_count"),
        BackupJobsSensor(coordinator, "backup_jobs"),
    ]
    if coordinator.ssh_enabled:
        entities.append(LastUpgradeSensor(coordinator, "last_upgrade"))
    async_add_entities(entities)

    # Geräte für Storages, VMs/CTs und freie Datenträger; neue kommen automatisch dazu
    known_storages: set[str] = set()
    known_guests: set[int] = set()
    known_disks: set[str] = set()

    @callback
    def _add_dynamic() -> None:
        data = coordinator.data
        new: list[SensorEntity] = []

        for name, info in data.storages.items():
            if name in known_storages:
                continue
            known_storages.add(name)
            new.extend(StorageSensor(coordinator, name, d) for d in STORAGE_SENSORS)
            if info.type in NETWORK_STORAGE_TYPES:
                new.append(StorageSensor(coordinator, name, STORAGE_SMART_STATUS))
            else:
                new.extend(
                    StorageSensor(coordinator, name, d)
                    for d in (STORAGE_SMART_STATUS, *STORAGE_SMART_SENSORS)
                )

        for vmid, guest in data.guest_info.items():
            if vmid in known_guests:
                continue
            known_guests.add(vmid)
            new.extend(
                GuestSensor(coordinator, vmid, d)
                for d in GUEST_SENSORS
                if guest.is_container or not d.container_only
            )

        for disk in data.unassigned_disks:
            ident = disk.serial or disk.devpath
            if ident in known_disks:
                continue
            known_disks.add(ident)
            new.extend(DiskSensor(coordinator, disk.devpath, d) for d in DISK_SENSORS)

        if new:
            async_add_entities(new)

    _add_dynamic()
    entry.async_on_unload(coordinator.async_add_listener(_add_dynamic))


# --------------------------------------------------------------------------- #
# Updates
# --------------------------------------------------------------------------- #


class UpdatesSensor(ProxmoxEntity, SensorEntity):
    _attr_icon = "mdi:package-up"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "Updates"

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.updates)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        updates = self.coordinator.data.updates
        return {
            "pakete": [p.as_text() for p in updates[:MAX_LISTED]],
            "gekuerzt": len(updates) > MAX_LISTED,
        }


class KernelUpdatesSensor(ProxmoxEntity, SensorEntity):
    _attr_icon = "mdi:chip"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "Updates"

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.kernel_updates)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"pakete": [p.as_text() for p in self.coordinator.data.kernel_updates]}


class RunningKernelSensor(ProxmoxEntity, SensorEntity):
    _attr_icon = "mdi:linux"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        return self.coordinator.data.running_kernel or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        return {
            "neuester_installierter_kernel": data.latest_kernel,
            "installierte_kernel": data.installed_kernels,
            "pve_version": data.pve_version,
        }


class LastUpgradeSensor(ProxmoxEntity, SensorEntity):
    _attr_icon = "mdi:clipboard-check-outline"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["success", "failed", "unknown"]

    @property
    def native_value(self) -> str:
        return self.coordinator.data.last_upgrade

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"logdatei": UPGRADE_LOG}


# --------------------------------------------------------------------------- #
# Backup
# --------------------------------------------------------------------------- #


class BackupScheduleSensor(ProxmoxEntity, SensorEntity):
    """Zeigt die Einstellungen des von HA verwalteten Backup-Jobs."""

    _attr_icon = "mdi:calendar-clock"

    @property
    def native_value(self) -> str | None:
        job = self.coordinator.data.managed_job
        if job is None:
            return None
        if job.schedule:
            return job.schedule.describe()
        return job.schedule_raw

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        job = data.managed_job
        if job is None:
            return {"eingerichtet": False}
        return {
            "eingerichtet": True,
            "aktiv": job.enabled,
            "speicher": job.storage,
            "wochentage": [WEEKDAY_SHORT_DE[d] for d in job.schedule.weekdays]
            if job.schedule
            else [],
            "uhrzeit": job.schedule.at.strftime("%H:%M") if job.schedule else None,
            "zeitplan_pve": job.schedule_raw,
            "aufbewahrung": describe_retention(job.retention),
            "gaeste": job.guests_text(data.guests),
            "modus": job.mode,
            "job_id": job.id,
        }


class BackupNextRunSensor(ProxmoxEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:calendar-arrow-right"

    @property
    def native_value(self) -> datetime | None:
        job = self.coordinator.data.managed_job
        if job is None or not job.enabled:
            return None
        if job.next_run:
            return dt_util.utc_from_timestamp(int(job.next_run))
        if job.schedule:
            return job.schedule.next_run(dt_util.now())
        return None


class BackupLastRunSensor(ProxmoxEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:backup-restore"

    @property
    def native_value(self) -> datetime | None:
        task = self.coordinator.data.last_backup
        if task is None:
            return None
        return task.end or task.start


class BackupLastResultSensor(ProxmoxEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["success", "warning", "failed", "running"]
    _attr_icon = "mdi:clipboard-check-outline"

    @property
    def native_value(self) -> str | None:
        task = self.coordinator.data.last_backup
        return task.result if task else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        task = self.coordinator.data.last_backup
        if task is None:
            return {}
        return {
            "status": task.status,
            "start": task.start.isoformat() if task.start else None,
            "ende": task.end.isoformat() if task.end else None,
            "upid": task.upid,
        }


class BackupCountSensor(ProxmoxEntity, SensorEntity):
    """Anzahl Backups auf dem Backup-Speicher des HA-Jobs."""

    _attr_icon = "mdi:archive"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "Backups"

    @property
    def native_value(self) -> int | None:
        if self.coordinator.data.managed_job is None:
            return None
        return len(self.coordinator.data.backup_files)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        files = data.backup_files
        total = sum(int(f.get("size") or 0) for f in files)
        newest: dict[str, str] = {}
        for f in files:  # neueste zuerst
            vmid = f.get("vmid")
            if vmid is None:
                continue
            label = f"{vmid} {data.guests.get(int(vmid), '')}".strip()
            if label not in newest and f.get("ctime"):
                newest[label] = dt_util.as_local(
                    dt_util.utc_from_timestamp(int(f["ctime"]))
                ).strftime("%d.%m.%Y %H:%M")
        return {
            "speicher": data.managed_job.storage if data.managed_job else None,
            "gesamtgroesse_gib": round(total / 1024**3, 2),
            "neuestes_backup_je_gast": newest,
        }


class BackupJobsSensor(ProxmoxEntity, SensorEntity):
    """Alle Backup-Jobs im Cluster (auch die nicht von HA angelegten)."""

    _attr_icon = "mdi:format-list-checks"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = "Jobs"

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.backup_jobs)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        return {
            "jobs": [
                {
                    "id": j.id,
                    "aktiv": j.enabled,
                    "zeitplan": j.schedule_raw,
                    "speicher": j.storage,
                    "gaeste": j.guests_text(data.guests),
                    "von_home_assistant": j is data.managed_job,
                }
                for j in data.backup_jobs
            ]
        }


# --------------------------------------------------------------------------- #
# Speicher
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, kw_only=True)
class StorageSensorDescription(SensorEntityDescription):
    value_fn: Callable[[ProxmoxData, str], Any]


def _storage_attr(attr: str) -> Callable[[ProxmoxData, str], Any]:
    def _fn(data: ProxmoxData, name: str) -> Any:
        info = data.storages.get(name)
        return getattr(info, attr) if info else None

    return _fn


def _size(key: str, attr: str, diagnostic: bool = False) -> StorageSensorDescription:
    return StorageSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=None if diagnostic else SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        value_fn=_storage_attr(attr),
    )


STORAGE_SENSORS: tuple[StorageSensorDescription, ...] = (
    _size("storage_used", "used"),
    _size("storage_free", "avail"),
    _size("storage_total", "total", diagnostic=True),
    StorageSensorDescription(
        key="storage_usage",
        translation_key="storage_usage",
        icon="mdi:harddisk",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=_storage_attr("usage_percent"),
    ),
)

SMART_OPTIONS = ["ok", "failed", "unknown", "network", "not_assigned"]


def _combined_smart(disks: list[DiskInfo]) -> str:
    states = {d.smart_state for d in disks}
    if "failed" in states:
        return "failed"
    if states == {"ok"}:
        return "ok"
    return "unknown"


def _storage_smart(data: ProxmoxData, name: str) -> str | None:
    info = data.storages.get(name)
    if info is None:
        return None
    if info.type in NETWORK_STORAGE_TYPES:
        return "network"
    disks = data.disks_of_storage(name)
    return _combined_smart(disks) if disks else "not_assigned"


def _storage_max(attr: str) -> Callable[[ProxmoxData, str], Any]:
    def _fn(data: ProxmoxData, name: str) -> Any:
        values = [getattr(d, attr) for d in data.disks_of_storage(name)]
        values = [v for v in values if v is not None]
        return max(values) if values else None

    return _fn


STORAGE_SMART_STATUS = StorageSensorDescription(
    key="storage_smart",
    translation_key="smart_status",
    icon="mdi:harddisk-plus",
    device_class=SensorDeviceClass.ENUM,
    options=SMART_OPTIONS,
    value_fn=_storage_smart,
)

STORAGE_SMART_SENSORS: tuple[StorageSensorDescription, ...] = (
    StorageSensorDescription(
        key="storage_temperature",
        translation_key="disk_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=_storage_max("temperature"),
    ),
    StorageSensorDescription(
        key="storage_wearout",
        translation_key="disk_wearout",
        icon="mdi:timer-sand",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=_storage_max("wearout"),
    ),
)


class StorageSensor(ProxmoxStorageEntity, SensorEntity):
    entity_description: StorageSensorDescription

    def __init__(
        self,
        coordinator: ProxmoxCoordinator,
        storage: str,
        description: StorageSensorDescription,
    ) -> None:
        super().__init__(coordinator, storage, description.key)
        self.entity_description = description
        self._attr_translation_key = description.translation_key

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data, self.storage_name)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        info = self.info
        if info is None:
            return None
        key = self.entity_description.key
        if key == "storage_usage":
            return {
                "typ": info.type,
                "inhalte": info.content,
                "aktiv": info.active,
                "freigegeben_im_cluster": info.shared,
                "fuer_backups_nutzbar": info.supports_backup,
            }
        if key == "storage_smart":
            return {
                "datentraeger": [
                    d.as_dict() for d in self.coordinator.data.disks_of_storage(self.storage_name)
                ]
            }
        return None


# --------------------------------------------------------------------------- #
# VMs / Container
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, kw_only=True)
class GuestSensorDescription(SensorEntityDescription):
    value_fn: Callable[[GuestInfo], Any]
    container_only: bool = False


def _started(guest: GuestInfo) -> datetime | None:
    if not guest.running or not guest.uptime:
        return None
    started = dt_util.utcnow() - timedelta(seconds=int(guest.uptime))
    return started.replace(second=0, microsecond=0)


def _guest_bytes(
    key: str, fn: Callable[[GuestInfo], Any], diagnostic: bool = False, container_only: bool = False
) -> GuestSensorDescription:
    return GuestSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=None if diagnostic else SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC if diagnostic else None,
        value_fn=fn,
        container_only=container_only,
    )


GUEST_STATES = ["running", "stopped", "paused", "unknown"]

GUEST_SENSORS: tuple[GuestSensorDescription, ...] = (
    GuestSensorDescription(
        key="guest_status",
        translation_key="guest_status",
        icon="mdi:server",
        device_class=SensorDeviceClass.ENUM,
        options=GUEST_STATES,
        value_fn=lambda g: g.status if g.status in GUEST_STATES else "unknown",
    ),
    GuestSensorDescription(
        key="guest_cpu",
        translation_key="guest_cpu",
        icon="mdi:cpu-64-bit",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=lambda g: g.cpu_percent,
    ),
    GuestSensorDescription(
        key="guest_cpus",
        translation_key="guest_cpus",
        icon="mdi:cpu-64-bit",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda g: g.maxcpu,
    ),
    _guest_bytes("guest_mem_used", lambda g: g.mem if g.running else 0),
    _guest_bytes("guest_mem_total", lambda g: g.maxmem, diagnostic=True),
    GuestSensorDescription(
        key="guest_mem_usage",
        translation_key="guest_mem_usage",
        icon="mdi:memory",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=lambda g: g.mem_percent if g.running else 0,
    ),
    _guest_bytes("guest_disk_size", lambda g: g.maxdisk),
    _guest_bytes("guest_disk_used", lambda g: g.disk_used, container_only=True),
    GuestSensorDescription(
        key="guest_disk_usage",
        translation_key="guest_disk_usage",
        icon="mdi:harddisk",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=lambda g: g.disk_percent,
        container_only=True,
    ),
    GuestSensorDescription(
        key="guest_started",
        translation_key="guest_started",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_started,
    ),
)


class GuestSensor(ProxmoxGuestEntity, SensorEntity):
    entity_description: GuestSensorDescription

    def __init__(
        self, coordinator: ProxmoxCoordinator, vmid: int, description: GuestSensorDescription
    ) -> None:
        super().__init__(coordinator, vmid, description.key)
        self.entity_description = description
        self._attr_translation_key = description.translation_key

    @property
    def native_value(self) -> Any:
        guest = self.guest
        return self.entity_description.value_fn(guest) if guest else None


# --------------------------------------------------------------------------- #
# Datenträger ohne Storage-Zuordnung (z.B. USB-Platte)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, kw_only=True)
class DiskSensorDescription(SensorEntityDescription):
    value_fn: Callable[[DiskInfo], Any]


DISK_SENSORS: tuple[DiskSensorDescription, ...] = (
    DiskSensorDescription(
        key="disk_smart",
        translation_key="smart_status",
        icon="mdi:harddisk-plus",
        device_class=SensorDeviceClass.ENUM,
        options=SMART_OPTIONS,
        value_fn=lambda d: d.smart_state,
    ),
    DiskSensorDescription(
        key="disk_temperature",
        translation_key="disk_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: d.temperature,
    ),
    DiskSensorDescription(
        key="disk_wearout",
        translation_key="disk_wearout",
        icon="mdi:timer-sand",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda d: d.wearout,
    ),
    DiskSensorDescription(
        key="disk_size",
        translation_key="disk_size",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.size,
    ),
    DiskSensorDescription(
        key="disk_power_on",
        translation_key="disk_power_on",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.power_on_hours,
    ),
)


class DiskSensor(ProxmoxDiskEntity, SensorEntity):
    entity_description: DiskSensorDescription

    def __init__(
        self, coordinator: ProxmoxCoordinator, devpath: str, description: DiskSensorDescription
    ) -> None:
        super().__init__(coordinator, devpath, description.key)
        self.entity_description = description
        self._attr_translation_key = description.translation_key

    @property
    def native_value(self) -> Any:
        disk = self.disk
        return self.entity_description.value_fn(disk) if disk else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key != "disk_smart" or self.disk is None:
            return None
        return self.disk.as_dict()
