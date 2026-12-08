"""Binärsensoren."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ProxmoxConfigEntry
from .entity import ProxmoxEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        RebootRequiredSensor(coordinator, "reboot_required"),
        BackupRunningSensor(coordinator, "backup_running"),
    ]
    if coordinator.ssh_enabled:
        entities.append(UpgradeRunningSensor(coordinator, "upgrade_running"))
    async_add_entities(entities)


class RebootRequiredSensor(ProxmoxEntity, BinarySensorEntity):
    """An, wenn ein neuerer Kernel installiert ist als gerade läuft."""

    _attr_icon = "mdi:restart-alert"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.reboot_required

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        return {
            "laufender_kernel": data.running_kernel,
            "installierter_kernel": data.latest_kernel,
        }


class BackupRunningSensor(ProxmoxEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.backup_running


class UpgradeRunningSensor(ProxmoxEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.upgrade_running
