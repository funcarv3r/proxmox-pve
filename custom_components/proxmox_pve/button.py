"""Knöpfe. Alle Aktionen laufen ausschließlich beim Drücken."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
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
    entities: list[ButtonEntity] = [
        RebootButton(coordinator, "reboot"),
        RefreshUpdatesButton(coordinator, "refresh_updates"),
        BackupNowButton(coordinator, "backup_now"),
    ]
    if coordinator.ssh_enabled:
        entities.append(InstallUpdatesButton(coordinator, "install_updates"))
    async_add_entities(entities)


class InstallUpdatesButton(ProxmoxEntity, ButtonEntity):
    _attr_icon = "mdi:package-down"

    async def async_press(self) -> None:
        await self.coordinator.async_install_updates()


class RebootButton(ProxmoxEntity, ButtonEntity):
    _attr_device_class = ButtonDeviceClass.RESTART

    async def async_press(self) -> None:
        await self.coordinator.async_reboot()


class RefreshUpdatesButton(ProxmoxEntity, ButtonEntity):
    _attr_icon = "mdi:refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    async def async_press(self) -> None:
        await self.coordinator.async_refresh_updates()


class BackupNowButton(ProxmoxEntity, ButtonEntity):
    _attr_icon = "mdi:content-save-move"

    async def async_press(self) -> None:
        await self.coordinator.async_backup_now()
