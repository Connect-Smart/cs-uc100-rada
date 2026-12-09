"""Binary sensors created from boolean decoded payload fields."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import TTNFieldEntity, setup_platform
from .fields import BINARY_SENSOR


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    setup_platform(hass, entry, async_add_entities, BINARY_SENSOR, TTNBinarySensor)


class TTNBinarySensor(TTNFieldEntity, BinarySensorEntity):
    """Boolean field."""

    @property
    def is_on(self) -> bool | None:
        value = self.raw_value
        return None if value is None else bool(value)
