"""Knoppen per Rada-box: spoelbeurt starten en stoppen."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import SIGNAL_NEW_FIELDS
from .entity import device_info
from .hub import TTNHub


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub: TTNHub = entry.runtime_data
    created: set[str] = set()

    @callback
    def _add(device_id: str, _keys: list[str] | None = None) -> None:
        if device_id in created or not hub.devices.get(device_id, {}).get("info", {}).get("box"):
            return
        created.add(device_id)
        async_add_entities([FlushStartButton(hub, device_id), FlushStopButton(hub, device_id)])

    for device_id in list(hub.box_devices()):
        _add(device_id)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_NEW_FIELDS.format(entry.entry_id), _add))


class _FlushButton(ButtonEntity):
    _attr_has_entity_name = True
    _key = ""

    def __init__(self, hub: TTNHub, device_id: str) -> None:
        self.hub = hub
        self.device_id = device_id
        self._attr_unique_id = f"{hub.app_id}_{device_id}_{self._key}"
        self._attr_device_info = device_info(hub, device_id)


class FlushStartButton(_FlushButton):
    _key = "flush_start"
    _attr_name = "Spoelbeurt starten"
    _attr_icon = "mdi:water-pump"

    async def async_press(self) -> None:
        await self.hub.flush.async_start(self.device_id)


class FlushStopButton(_FlushButton):
    _key = "flush_stop"
    _attr_name = "Spoelbeurt stoppen"
    _attr_icon = "mdi:water-pump-off"

    async def async_press(self) -> None:
        await self.hub.flush.async_stop(self.device_id)
