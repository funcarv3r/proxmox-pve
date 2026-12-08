"""Basisklassen für Entitäten."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ProxmoxCoordinator, StorageInfo


def node_device_id(coordinator: ProxmoxCoordinator) -> tuple[str, str]:
    return (DOMAIN, f"{coordinator.config_entry.entry_id}_node")


class ProxmoxEntity(CoordinatorEntity[ProxmoxCoordinator]):
    """Entität am Gerät „Node“."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ProxmoxCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_translation_key = key
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{key}"
        data = coordinator.data
        self._attr_device_info = DeviceInfo(
            identifiers={node_device_id(coordinator)},
            name=coordinator.config_entry.title,
            manufacturer="Proxmox Server Solutions",
            model="Proxmox VE",
            sw_version=data.pve_version if data else None,
            configuration_url=coordinator.api.web_url,
        )


class ProxmoxStorageEntity(CoordinatorEntity[ProxmoxCoordinator]):
    """Entität an einem eigenen Gerät je Speicher."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ProxmoxCoordinator, storage: str, key: str) -> None:
        super().__init__(coordinator)
        self.storage_name = storage
        entry_id = coordinator.config_entry.entry_id
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry_id}_storage_{storage}_{key}"
        info = coordinator.data.storages.get(storage)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_storage_{storage}")},
            name=f"{coordinator.node} Speicher {storage}",
            manufacturer="Proxmox Server Solutions",
            model=f"Storage ({info.type})" if info else "Storage",
            via_device=node_device_id(coordinator),
        )

    @property
    def info(self) -> StorageInfo | None:
        return self.coordinator.data.storages.get(self.storage_name)

    @property
    def available(self) -> bool:
        info = self.info
        return super().available and info is not None and info.total is not None
