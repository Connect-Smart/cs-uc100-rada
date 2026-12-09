"""Base entity and dynamic platform setup."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_NEW_FIELDS, SIGNAL_UPDATE
from .fields import FieldMeta, meta_for
from .hub import TTNHub


class TTNFieldEntity(Entity):
    """One field of the decoded payload of one TTN device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: TTNHub, device_id: str, key: str, meta: FieldMeta) -> None:
        self.hub = hub
        self.device_id = device_id
        self.key = key
        self.meta = meta
        self._attr_unique_id = f"{hub.app_id}_{device_id}_{key}"
        self._attr_name = meta.name
        self._attr_icon = meta.icon
        self._attr_entity_category = meta.category
        self._attr_entity_registry_enabled_default = meta.enabled
        if meta.device_class:
            self._attr_device_class = meta.device_class
        info = hub.devices.get(device_id, {}).get("info", {})
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{hub.app_id}_{device_id}")},
            name=device_id,
            manufacturer=info.get("manufacturer") or "The Things Network",
            model=info.get("model") or "LoRaWAN-apparaat",
            serial_number=info.get("dev_eui"),
        )

    @property
    def raw_value(self) -> Any:
        return self.hub.devices.get(self.device_id, {}).get("fields", {}).get(self.key)

    @property
    def available(self) -> bool:
        return self.hub.is_fresh(self.device_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_UPDATE.format(self.hub.entry.entry_id), self._async_update
            )
        )

    @callback
    def _async_update(self, device_id: str) -> None:
        if device_id == self.device_id:
            self.async_write_ha_state()


def setup_platform(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    platform: str,
    factory: Callable[[TTNHub, str, str, FieldMeta], Entity],
) -> None:
    """Create entities for known fields now and for new fields when they arrive."""
    hub: TTNHub = entry.runtime_data
    created: set[tuple[str, str]] = set()

    @callback
    def _add(device_id: str, keys: list[str]) -> None:
        fields = hub.devices.get(device_id, {}).get("fields", {})
        new = []
        for key in keys:
            meta = meta_for(key, fields.get(key))
            if meta is None or meta.platform != platform or (device_id, key) in created:
                continue
            created.add((device_id, key))
            new.append(factory(hub, device_id, key, meta))
        if new:
            async_add_entities(new)

    for device_id, dev in hub.devices.items():
        _add(device_id, list(dev.get("fields", {})))

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_NEW_FIELDS.format(entry.entry_id), _add)
    )
