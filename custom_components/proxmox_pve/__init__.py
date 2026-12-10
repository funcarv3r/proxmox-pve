"""PVE Manager – Updates, Speicher und Backups eines Proxmox-VE-Hosts."""

from __future__ import annotations

from homeassistant.const import CONF_HOST, CONF_PORT, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ProxmoxApi
from .const import CONF_NODE, CONF_SSH_ENABLED, CONF_TOKEN_ID, CONF_TOKEN_SECRET
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator
from .ssh import PveSshClient

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
]


def create_api(hass: HomeAssistant, data: dict) -> ProxmoxApi:
    session = async_get_clientsession(hass, verify_ssl=data.get(CONF_VERIFY_SSL, False))
    return ProxmoxApi(
        session,
        data[CONF_HOST],
        data[CONF_PORT],
        data[CONF_TOKEN_ID],
        data[CONF_TOKEN_SECRET],
    )


async def async_setup_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> bool:
    # Ältere Titel auf „PVE Manager: <node>“ umstellen (selbst vergebene bleiben)
    node = entry.data[CONF_NODE]
    if entry.title in (f"Proxmox {node}", f"PVE: {node}", f"Proxmox PVE: {node}"):
        hass.config_entries.async_update_entry(entry, title=f"PVE Manager: {node}")

    api = create_api(hass, dict(entry.data))
    ssh = (
        PveSshClient.from_data(hass, entry.data)
        if entry.data.get(CONF_SSH_ENABLED)
        else None
    )
    coordinator = ProxmoxCoordinator(hass, entry, api, entry.data[CONF_NODE], ssh)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload_entry(hass: HomeAssistant, entry: ProxmoxConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
