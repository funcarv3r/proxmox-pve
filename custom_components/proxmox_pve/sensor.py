"""Sensoren: Updates, Kernel, Backup, Speicher."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .backup import WEEKDAY_SHORT_DE, describe_retention
from .const import UPGRADE_LOG
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator, ProxmoxData
from .entity import ProxmoxEntity, ProxmoxStorageEntity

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

    # Speicher: je Speicher ein Gerät mit drei Sensoren, neue Speicher kommen automatisch dazu
    known: set[str] = set()

    @callback
    def _add_storages() -> None:
        new = [s for s in coordinator.data.storages if s not in known]
        if not new:
            return
        known.update(new)
        async_add_entities(
            StorageSensor(coordinator, name, desc)
            for name in new
            for desc in STORAGE_SENSORS
        )

    _add_storages()
    entry.async_on_unload(coordinator.async_add_listener(_add_storages))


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


STORAGE_SENSORS: tuple[StorageSensorDescription, ...] = (
    StorageSensorDescription(
        key="storage_used",
        translation_key="storage_used",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        value_fn=_storage_attr("used"),
    ),
    StorageSensorDescription(
        key="storage_free",
        translation_key="storage_free",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        value_fn=_storage_attr("avail"),
    ),
    StorageSensorDescription(
        key="storage_total",
        translation_key="storage_total",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_storage_attr("total"),
    ),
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

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data, self.storage_name)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key != "storage_usage" or self.info is None:
            return None
        info = self.info
        return {
            "typ": info.type,
            "inhalte": info.content,
            "aktiv": info.active,
            "freigegeben_im_cluster": info.shared,
            "fuer_backups_nutzbar": info.supports_backup,
        }
