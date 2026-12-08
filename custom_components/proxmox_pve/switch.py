"""Schalter: Backup-Job aktiv/inaktiv."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ProxmoxConfigEntry
from .entity import ProxmoxEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([BackupEnabledSwitch(entry.runtime_data, "backup_enabled")])


class BackupEnabledSwitch(ProxmoxEntity, SwitchEntity):
    _attr_icon = "mdi:calendar-check"

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.managed_job is not None

    @property
    def is_on(self) -> bool | None:
        job = self.coordinator.data.managed_job
        return job.enabled if job else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_backup_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_backup_enabled(False)
