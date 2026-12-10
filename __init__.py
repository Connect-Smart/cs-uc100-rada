"""CS UC100 Rada: Rada Outlook-boxen via Milesight UC100 en TTN, met desinfectieknop per box."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .disinfect import DisinfectionManager
from .hub import TTNHub

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub = TTNHub(hass, entry)
    await hub.async_start()
    hub.disinfect = DisinfectionManager(hass, hub, entry)
    hub.disinfect.async_setup()
    entry.runtime_data = hub
    _remove_filtered_devices(hass, entry, hub)
    _remove_old_flush_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        entry.runtime_data.disinfect.async_unload()
        await entry.runtime_data.async_stop()
    return unloaded


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _remove_filtered_devices(hass: HomeAssistant, entry: ConfigEntry, hub: TTNHub) -> None:
    """Verwijder HA-devices (en hun entiteiten) die buiten het devicefilter vallen."""
    registry = dr.async_get(hass)
    prefix = f"{hub.app_id}_"
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        for domain, ident in device.identifiers:
            if domain == DOMAIN and ident.startswith(prefix) and not hub.wants(ident[len(prefix):]):
                registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)
                break


# entiteiten van de spoelknop uit versie 0.3 (vervangen door thermische desinfectie)
OLD_FLUSH_SUFFIXES = ("_flush_start", "_flush_stop", "_flush_job", "_flush_job_start", "_flush_job_info")


def _remove_old_flush_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    registry = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(registry, entry.entry_id):
        if ent.unique_id.endswith(OLD_FLUSH_SUFFIXES):
            registry.async_remove(ent.entity_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Handmatig verwijderen mag; bij een nieuw bericht komt het device terug (tenzij gefilterd)."""
    hub: TTNHub = entry.runtime_data
    prefix = f"{hub.app_id}_"
    for domain, ident in device.identifiers:
        if domain == DOMAIN and ident.startswith(prefix):
            hub.devices.pop(ident[len(prefix):], None)
    return True
